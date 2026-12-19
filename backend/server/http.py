from contextlib import asynccontextmanager
import os
import re
from typing import AsyncIterator, Awaitable, Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.responses import Response
from sqlalchemy.orm import Session, sessionmaker
from starlette.middleware.trustedhost import TrustedHostMiddleware

from backend.activity.browser.schema import BrowserCapture
from backend.activity.browser.storage import DeliveryConflict, save_capture
from backend.database.main import initialize_database, session


def create_app(sessions: sessionmaker[Session] = session,
               on_saved: Callable[[dict[str, object]], None] | None = None) -> FastAPI:
    """`on_saved` hears about every new or changed capture (the desktop backend tells the app)."""
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        initialize_database(sessions.kw["bind"])
        yield

    app = FastAPI(title="Local Second Brain", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]"])

    @app.middleware("http")
    async def guard_browser_posts(request: Request,
                                  call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if request.url.path == "/events":
            origin = request.headers.get("origin")
            if origin and not re.fullmatch(r"chrome-extension://[a-p]{32}", origin):
                return JSONResponse({"detail": "Only local extension requests are accepted"}, status_code=403)
            if (request.headers.get("x-second-brain") != "browser-extension"
                    or request.headers.get("content-type", "").split(";")[0] != "application/json"):
                return JSONResponse({"detail": "Expected extension JSON request"}, status_code=403)
            length = request.headers.get("content-length")
            if length is None or not length.isdigit() or int(length) > 8 * 1024 * 1024:
                return JSONResponse({"detail": "Missing or excessive request length"}, status_code=413)
        return await call_next(request)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/events")
    def receive_capture(capture: BrowserCapture) -> dict[str, object]:
        try:
            result: dict[str, object] = save_capture(capture, sessions)
        except DeliveryConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        if on_saved is not None and not result.get("duplicate"):
            on_saved(result)
        return result

    return app


app = create_app()


# The desktop backend (main.py) runs this receiver itself; this command is for running it alone.
PORT: int = int(os.environ.get("SECOND_BRAIN_PORT", "8000"))


def main() -> None:
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=PORT)


if __name__ == "__main__":
    main()
