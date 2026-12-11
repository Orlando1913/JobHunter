from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import TextIO
from urllib.parse import urlsplit

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[1]
APP_HOST = "127.0.0.1"
APP_PORT = 8000
WEBHOOK_PORT = 8001
STARTUP_TIMEOUT_SECONDS = 30


def normalize_ngrok_domain(value: str) -> str:
    value = value.strip()
    if "://" not in value:
        value = f"https://{value}"
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as error:
        raise RuntimeError("NGROK_DOMAIN no es un dominio valido.") from error
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or port is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or parsed.username
        or parsed.password
    ):
        raise RuntimeError(
            "NGROK_DOMAIN debe ser solo el hostname del dominio HTTPS "
            "asignado, sin ruta ni puerto."
        )
    return parsed.hostname


def build_webhook_url(public_base_url: str) -> str:
    return f"{public_base_url.rstrip('/')}/webhooks/twilio/whatsapp"


def _port_is_listening(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
        connection.settimeout(0.25)
        return connection.connect_ex((APP_HOST, port)) == 0


def ensure_ports_are_free() -> None:
    occupied = [
        port
        for port in (APP_PORT, WEBHOOK_PORT)
        if _port_is_listening(port)
    ]
    if occupied:
        ports = ", ".join(str(port) for port in occupied)
        raise RuntimeError(
            f"Los puertos {ports} ya estan ocupados. Deten las instancias "
            "anteriores de Jobhunter y vuelve a ejecutar."
        )


def _relay_output(label: str, stream: TextIO) -> None:
    for line in stream:
        print(f"[{label}] {line}", end="", flush=True)


def _start_process(
    label: str,
    command: list[str],
    processes: list[tuple[str, subprocess.Popen[str]]],
    environment: dict[str, str] | None = None,
) -> subprocess.Popen[str]:
    process = subprocess.Popen(
        command,
        cwd=PROJECT_ROOT,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    processes.append((label, process))
    if process.stdout is not None:
        threading.Thread(
            target=_relay_output,
            args=(label, process.stdout),
            daemon=True,
        ).start()
    return process


def _stop_processes(
    processes: list[tuple[str, subprocess.Popen[str]]],
) -> None:
    for _, process in reversed(processes):
        if process.poll() is None:
            process.terminate()
    for _, process in reversed(processes):
        if process.poll() is None:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def wait_for_port(
    port: int,
    process: subprocess.Popen[str],
    timeout: int = STARTUP_TIMEOUT_SECONDS,
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                f"El servidor del puerto {port} terminó durante el inicio."
            )
        if _port_is_listening(port):
            return
        time.sleep(0.25)
    raise RuntimeError(f"El servidor no abrió el puerto {port} a tiempo.")


def main() -> int:
    processes: list[tuple[str, subprocess.Popen[str]]] = []
    try:
        ensure_ports_are_free()
        load_dotenv(PROJECT_ROOT / ".env")
        missing = [
            name
            for name in ("NGROK_AUTHTOKEN", "NGROK_DOMAIN")
            if not os.getenv(name, "").strip()
        ]
        if missing:
            raise RuntimeError(
                "Configura estas variables en .env: "
                + ", ".join(missing)
                + ". Usa el authtoken nuevo y el dominio asignado por ngrok."
            )

        domain = normalize_ngrok_domain(os.environ["NGROK_DOMAIN"])
        os.environ["NGROK_DOMAIN"] = domain
        webhook_url = build_webhook_url(f"https://{domain}")
        child_environment = os.environ.copy()
        child_environment["TWILIO_WEBHOOK_PUBLIC_URL"] = webhook_url
        python = sys.executable
        app_process = _start_process(
            "app",
            [
                python,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                APP_HOST,
                "--port",
                str(APP_PORT),
            ],
            processes,
            child_environment,
        )
        webhook_process = _start_process(
            "webhook",
            [
                python,
                "-m",
                "uvicorn",
                "app.main:twilio_webhook_app",
                "--host",
                APP_HOST,
                "--port",
                str(WEBHOOK_PORT),
            ],
            processes,
            child_environment,
        )
        wait_for_port(APP_PORT, app_process)
        wait_for_port(WEBHOOK_PORT, webhook_process)

        print("\nJobhunter esta listo.")
        print(f"Aplicacion: http://{APP_HOST}:{APP_PORT}")
        print(f"Webhook para Twilio Sandbox: {webhook_url}")
        print(
            "Configura esa URL en Twilio: Sandbox > When a message comes in "
            "(POST). Usa el dominio asignado de forma estable en ngrok."
        )
        print("Presiona Ctrl+C para detener app, webhook y el tunel.")

        while True:
            for label, process in processes:
                return_code = process.poll()
                if return_code is not None:
                    raise RuntimeError(
                        f"El proceso {label} terminó con código {return_code}."
                    )
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nDeteniendo servicios...")
        return 0
    except RuntimeError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    finally:
        _stop_processes(processes)


if __name__ == "__main__":
    raise SystemExit(main())
