from __future__ import annotations

import argparse
import os
from pathlib import Path

import uvicorn

from .main import DEFAULT_HARDWARE, DEFAULT_PARAMS, create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="Пульт манипулятора Chipscale")
    parser.add_argument("--host", default="127.0.0.1", help="адрес веб-сервера")
    parser.add_argument("--port", type=int, default=8080, help="порт")
    parser.add_argument(
        "--backend",
        default=os.environ.get("MACHINE_BACKEND", "sim"),
        choices=["sim", "hardware"],
        help="sim — цифровой двойник, hardware — Klipper + pigpio",
    )
    parser.add_argument(
        "--speed",
        type=float,
        default=1.0,
        help="ускорение времени симулятора (2 = в 2 раза быстрее реального)",
    )
    parser.add_argument("--params", type=Path, default=DEFAULT_PARAMS)
    parser.add_argument("--hardware", type=Path, default=DEFAULT_HARDWARE)
    parser.add_argument("--log-level", default="info")
    args = parser.parse_args()

    app = create_app(
        backend_name=args.backend,
        params_path=args.params,
        hardware_path=args.hardware,
        speed_scale=args.speed,
    )
    print(f"Пульт: http://{args.host}:{args.port}  (бэкенд: {args.backend})")
    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)


if __name__ == "__main__":
    main()
