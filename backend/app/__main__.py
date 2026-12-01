"""Local entrypoint: `python -m app` starts Uvicorn with the production-safe options.

Equivalent to: uvicorn app.main:create_app --factory --host $HOST --port $PORT --workers $WORKERS
               --no-access-log --no-server-header --proxy-headers
(the access log is written by the application in JSON, without raw URLs).
"""

import os

import uvicorn


def main() -> None:
    uvicorn.run(
        "app.main:create_app",
        factory=True,
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8000")),
        workers=int(os.environ.get("WORKERS", "1")),
        access_log=False,
        server_header=False,
        proxy_headers=True,
        forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"),
        timeout_keep_alive=5,
        log_config=None,          # logging is configured by the application (JSON on stdout)
    )


if __name__ == "__main__":
    main()
