"""Persistencia: checkpointer del grafo + registro de pedidos en vuelo.

Dos cosas distintas viven en el mismo archivo SQLite:

1. El **checkpointer** de LangGraph, que guarda el estado completo del grafo.
   Es lo que permite que un pedido pausado sobreviva a un reinicio.
2. El **registro** (`order_threads`), un indice propio que responde tres
   preguntas que el checkpointer no sabe contestar:
     - llega un mensaje de +57311...: a que `thread_id` pertenece?
     - que pedidos llevan mas de 24h esperando y hay que vencer?
     - ya procesamos este `order_id` antes? (idempotencia)

Para produccion multi-instancia se cambia `SqliteSaver` por `PostgresSaver`
y este registro por la misma tabla en Postgres. La interfaz no cambia.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver

from .config import settings
from .utils import normalize_phone

# Estados del registro (no del pedido: del *seguimiento* del pedido).
PENDING_CUSTOMER = "ESPERANDO_CLIENTE"
PENDING_HUMAN = "ESPERANDO_HUMANO"
DONE = "CERRADO"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(moment: datetime) -> str:
    """UTC sin tzinfo: asi el orden lexicografico == orden cronologico."""
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    return moment.isoformat(timespec="seconds")


def canonical_phone(phone: str) -> str:
    """Formato unico de telefono para guardar y para buscar.

    Se aplica en la escritura Y en la lectura: si las dos puntas no usan el
    mismo formato, el WhatsApp entrante no encuentra su pedido.
    """
    return normalize_phone(phone, settings.default_country_code)


@dataclass(frozen=True)
class TrackedOrder:
    order_id: str
    thread_id: str
    phone: str
    tracking: str
    detail: str
    deadline: str | None
    created_at: str
    updated_at: str

    @property
    def is_pending(self) -> bool:
        return self.tracking != DONE


def connect(db_path: Path | str) -> sqlite3.Connection:
    """Abre una conexion lista para uso concurrente."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row
    return conn


def open_checkpointer(db_path: Path | str) -> SqliteSaver:
    """Checkpointer persistente de LangGraph sobre el mismo archivo."""
    saver = SqliteSaver(connect(db_path))
    saver.setup()
    return saver


class OrderRegistry:
    """Indice de pedidos en vuelo."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self.setup()

    def setup(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS order_threads (
                order_id   TEXT PRIMARY KEY,
                thread_id  TEXT NOT NULL UNIQUE,
                phone      TEXT NOT NULL DEFAULT '',
                tracking   TEXT NOT NULL,
                detail     TEXT NOT NULL DEFAULT '',
                deadline   TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS ix_threads_phone    ON order_threads(phone);
            CREATE INDEX IF NOT EXISTS ix_threads_tracking ON order_threads(tracking);

            -- Eventos ya procesados, para que un reintento de webhook no
            -- vuelva a aplicarse. Shopify y Meta reintentan sin avisar.
            CREATE TABLE IF NOT EXISTS processed_events (
                event_id TEXT PRIMARY KEY,
                seen_at  TEXT NOT NULL
            );

            -- Decisiones que no se pudieron escribir de vuelta en Shopify.
            -- La decision ya se tomo y es correcta; lo que fallo es dejar el
            -- rastro en la tienda. Se guarda para reintentarlo despues en vez
            -- de perderlo en silencio.
            CREATE TABLE IF NOT EXISTS sync_failures (
                order_id   TEXT PRIMARY KEY,
                thread_id  TEXT NOT NULL,
                payload    TEXT NOT NULL,
                error      TEXT NOT NULL,
                attempts   INTEGER NOT NULL DEFAULT 1,
                first_seen TEXT NOT NULL,
                last_seen  TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    # --- Escrituras a Shopify pendientes -----------------------------------
    def record_sync_failure(
        self, order_id: str, thread_id: str, payload: str, error: str, now: datetime
    ) -> None:
        stamp = to_iso(now)
        self._conn.execute(
            "INSERT INTO sync_failures"
            " (order_id, thread_id, payload, error, attempts, first_seen, last_seen)"
            " VALUES (?, ?, ?, ?, 1, ?, ?)"
            " ON CONFLICT(order_id) DO UPDATE SET"
            "   error = excluded.error,"
            "   payload = excluded.payload,"
            "   attempts = sync_failures.attempts + 1,"
            "   last_seen = excluded.last_seen",
            (order_id, thread_id, payload, error, stamp, stamp),
        )
        self._conn.commit()

    def clear_sync_failure(self, order_id: str) -> None:
        self._conn.execute("DELETE FROM sync_failures WHERE order_id = ?", (order_id,))
        self._conn.commit()

    def sync_failures(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM sync_failures ORDER BY first_seen ASC"
        ).fetchall()
        return [dict(row) for row in rows]

    def claim_event(self, event_id: str, now: datetime) -> bool:
        """Reserva un evento. Devuelve False si ya se habia procesado.

        La unicidad la garantiza la clave primaria, no una consulta previa:
        asi dos entregas simultaneas del mismo webhook no se cuelan las dos.
        """
        if not event_id:
            # Sin identificador no hay forma de deduplicar. Se procesa, porque
            # perder un pedido es peor que procesarlo dos veces (y aguas abajo
            # `start_order` es idempotente por `order_id`).
            return True
        try:
            self._conn.execute(
                "INSERT INTO processed_events (event_id, seen_at) VALUES (?, ?)",
                (event_id, to_iso(now)),
            )
            self._conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    # --- Escritura ---------------------------------------------------------
    def create(self, order_id: str, thread_id: str, phone: str, now: datetime) -> TrackedOrder:
        stamp = to_iso(now)
        self._conn.execute(
            "INSERT INTO order_threads"
            " (order_id, thread_id, phone, tracking, detail, deadline, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, '', NULL, ?, ?)",
            (order_id, thread_id, canonical_phone(phone), PENDING_HUMAN, stamp, stamp),
        )
        self._conn.commit()
        return self.get_by_order(order_id)  # type: ignore[return-value]

    def _update(self, thread_id: str, **fields: Any) -> None:
        fields["updated_at"] = to_iso(fields.pop("now", utc_now()))
        assignments = ", ".join("{0} = ?".format(k) for k in fields)
        self._conn.execute(
            "UPDATE order_threads SET {0} WHERE thread_id = ?".format(assignments),
            (*fields.values(), thread_id),
        )
        self._conn.commit()

    def mark_waiting_customer(
        self, thread_id: str, phone: str, deadline: datetime, now: datetime
    ) -> None:
        """El pedido espera un mensaje entrante de WhatsApp."""
        canonical = canonical_phone(phone)
        self._update(
            thread_id,
            tracking=PENDING_CUSTOMER,
            phone=canonical,
            deadline=to_iso(deadline),
            detail="Esperando respuesta de {0}".format(canonical),
            now=now,
        )

    def mark_waiting_human(self, thread_id: str, detail: str, now: datetime) -> None:
        """El pedido espera a una persona del equipo."""
        self._update(thread_id, tracking=PENDING_HUMAN, deadline=None, detail=detail, now=now)

    def mark_done(self, thread_id: str, detail: str, now: datetime) -> None:
        self._update(thread_id, tracking=DONE, deadline=None, detail=detail, now=now)

    # --- Lectura -----------------------------------------------------------
    def _row(self, row: sqlite3.Row | None) -> TrackedOrder | None:
        return TrackedOrder(**dict(row)) if row is not None else None

    def get_by_order(self, order_id: str) -> TrackedOrder | None:
        return self._row(
            self._conn.execute(
                "SELECT * FROM order_threads WHERE order_id = ?", (order_id,)
            ).fetchone()
        )

    def get_by_thread(self, thread_id: str) -> TrackedOrder | None:
        return self._row(
            self._conn.execute(
                "SELECT * FROM order_threads WHERE thread_id = ?", (thread_id,)
            ).fetchone()
        )

    def find_awaiting_reply(self, phone: str) -> TrackedOrder | None:
        """A que pedido pertenece un mensaje entrante de este numero.

        Si hay varios, gana el mas antiguo: es el que lleva mas esperando.
        """
        return self._row(
            self._conn.execute(
                "SELECT * FROM order_threads WHERE phone = ? AND tracking = ?"
                " ORDER BY updated_at ASC LIMIT 1",
                (canonical_phone(phone), PENDING_CUSTOMER),
            ).fetchone()
        )

    def find_expired(self, now: datetime) -> list[TrackedOrder]:
        """Pedidos cuya ventana de espera ya vencio."""
        rows = self._conn.execute(
            "SELECT * FROM order_threads WHERE tracking = ? AND deadline IS NOT NULL"
            " AND deadline <= ? ORDER BY deadline ASC",
            (PENDING_CUSTOMER, to_iso(now)),
        ).fetchall()
        return [self._row(r) for r in rows]  # type: ignore[misc]

    def pending(self) -> list[TrackedOrder]:
        rows = self._conn.execute(
            "SELECT * FROM order_threads WHERE tracking != ? ORDER BY created_at ASC",
            (DONE,),
        ).fetchall()
        return [self._row(r) for r in rows]  # type: ignore[misc]

    def all(self) -> list[TrackedOrder]:
        rows = self._conn.execute(
            "SELECT * FROM order_threads ORDER BY created_at ASC"
        ).fetchall()
        return [self._row(r) for r in rows]  # type: ignore[misc]
