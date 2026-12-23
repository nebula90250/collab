import asyncio
import logging

from dishka import AsyncContainer, Scope

from app.chain.collator import Collator

log = logging.getLogger(__name__)


async def indexer_loop(container: AsyncContainer, interval: float) -> None:
    """Periodically pull new contract logs into the database.

    Every tick opens its own Dishka REQUEST scope, exactly like an HTTP request would.
    """
    while True:
        try:
            async with container(scope=Scope.REQUEST) as request:
                collator = await request.get(Collator)
                await collator.sync()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - never let the loop die
            log.exception('indexer tick failed')
        await asyncio.sleep(interval)
