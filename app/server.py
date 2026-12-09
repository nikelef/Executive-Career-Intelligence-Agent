import argparse

import uvicorn

from app.config import Settings


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    settings = Settings()
    if (
        args.host not in {"127.0.0.1", "::1", "localhost"}
        and len(settings.auth_token.get_secret_value()) < 32
    ):
        parser.error("A 32-character ECIA_AUTH_TOKEN is required for a non-local bind")
    uvicorn.run("app.main:api", host=args.host, port=args.port, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
