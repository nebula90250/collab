import asyncio
import logging
from contextlib import asynccontextmanager

from dishka import AsyncContainer, make_async_container
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routes import api
from app.config import get_settings
from app.errors import AppError
from app.indexer import indexer_loop
from app.providers import ChainProvider, DbProvider, RequestProvider

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
log = logging.getLogger(__name__)

settings = get_settings()


def create_app(container: AsyncContainer | None = None) -> FastAPI:
    container = container or make_async_container(DbProvider(), ChainProvider(), RequestProvider())

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        task: asyncio.Task | None = None
        if settings.indexer_enabled and settings.contracts_configured:
            task = asyncio.create_task(indexer_loop(container, settings.indexer_interval_seconds))
            log.info('indexer started (interval=%ss)', settings.indexer_interval_seconds)
        yield
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await container.close()

    app = FastAPI(
        title=settings.app_name,
        version='0.1.0',
        summary='Testnet freelance marketplace: escrowed $COLLAB task payments',
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=['*'],
        allow_methods=['*'],
        allow_headers=['*'],
    )
    setup_dishka(container, app)

    @app.exception_handler(AppError)
    async def app_error_handler(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse({'error': exc.message, 'type': type(exc).__name__}, status_code=exc.status_code)

    app.include_router(api)
    return app


app = create_app()


if __name__ == '__main__':
    import uvicorn

    uvicorn.run('app.main:app', host='0.0.0.0', port=8000, reload=True)
