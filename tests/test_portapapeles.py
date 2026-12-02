"""No confundir un comando con un secreto.

Al usuario se le da una linea para copiar y ejecutar, y esa linea lee el
portapapeles para tomar el secreto de ahi. Copiar el comando PISA el secreto
que acababa de copiar, y la herramienta le acababa ofreciendo guardar su
propia linea de invocacion como si fuera la llave.

Paso de verdad, con la llave de Dropi: el portapapeles traia
`cd "C:\\...\\novamarket_agents"; .venv\\Scripts\\python.exe main.py
--set-secret dropi` y se ofrecio guardar eso.
"""

from __future__ import annotations

import pytest

import main


COMANDOS = [
    'cd "C:\\Users\\X\\novamarket_agents"; .venv\\Scripts\\python.exe main.py --set-secret dropi',
    "python main.py --set-key",
    "cd /home/x && python main.py --serve",
    "powershell -NoProfile -Command Get-Clipboard",
    ".venv/Scripts/python.exe main.py --bandeja",
]

SECRETOS_DE_VERDAD = [
    "eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9.eyJpc3MiOiJodHRwOi8vZXhhbXBsZSJ9.abc",
    # Valores de ejemplo, a proposito sin el formato de una clave real.
    "shpat_EJEMPLO_no_es_una_clave_real",
    "AIza_EJEMPLO_no_es_una_clave_real",
    "EAAG_EJEMPLO_no_es_un_token_real",
    "un-token-inventado-pero-largo-de-verdad-1234567890",
]


@pytest.mark.parametrize("texto", COMANDOS)
def test_reconoce_un_comando(texto) -> None:
    assert main.parece_comando(texto) is True


@pytest.mark.parametrize("texto", SECRETOS_DE_VERDAD)
def test_no_confunde_un_secreto_con_un_comando(texto) -> None:
    """Lo caro seria lo contrario: rechazar la llave buena."""
    assert main.parece_comando(texto) is False


def test_no_distingue_mayusculas() -> None:
    assert main.parece_comando("CD C:\\X; .VENV\\Scripts\\Python.exe MAIN.PY") is True


def test_un_portapapeles_vacio_no_es_comando() -> None:
    assert main.parece_comando("") is False


# ---------------------------------------------------------------------------
# El guardia sobre el valor final, no solo sobre el portapapeles
# ---------------------------------------------------------------------------
def _correr_set_secret(monkeypatch, pegado: str, env, capsys):
    """Simula: portapapeles inservible y el usuario pegando `pegado` a mano."""
    import getpass

    monkeypatch.setattr(main, "read_clipboard", lambda: "")
    # `cmd_set_secret` importa getpass dentro de la funcion, asi que se
    # sustituye en el modulo, no en `main`.
    monkeypatch.setattr(getpass, "getpass", lambda _: pegado)
    monkeypatch.setattr(main, "ENV_PATH", env)
    capsys.readouterr()
    main.cmd_set_secret("dropi")
    return capsys.readouterr().out


def test_pegar_un_comando_a_mano_no_se_guarda(tmp_path, monkeypatch, capsys) -> None:
    """El agujero real: el guardia solo miraba el portapapeles.

    Pegando con clic derecho en el prompt, el comando entraba igual. Asi se
    guardo la propia linea de invocacion como si fuera la llave de Dropi.
    """
    env = tmp_path / ".env"
    env.write_text("", encoding="utf-8")
    comando = COMANDOS[0]

    salida = _correr_set_secret(monkeypatch, comando, env, capsys)

    assert "comando" in salida.lower()
    assert "DROPI_INTEGRATION_KEY" not in env.read_text(encoding="utf-8")


def test_un_secreto_de_verdad_si_se_guarda(tmp_path, monkeypatch, capsys) -> None:
    """Lo caro seria bloquear la llave buena."""
    env = tmp_path / ".env"
    env.write_text("", encoding="utf-8")
    llave = "eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9.eyJpc3MiOiJkcm9waSJ9.firmafalsa"

    _correr_set_secret(monkeypatch, llave, env, capsys)

    assert "DROPI_INTEGRATION_KEY={0}".format(llave) in env.read_text(encoding="utf-8")
