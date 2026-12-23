"""Dishka helpers for FastAPI.

Auth does not belong to the DI container (it depends on a request header), so it is
exposed as a plain FastAPI dependency. The access service is resolved from Dishka via
`FromDishka` inside that dependency.
"""

from collections.abc import Awaitable, Callable

from dishka import FromDishka
from dishka.integrations.fastapi import inject
from fastapi import Depends, Header

from app.db.models import UserDataset
from app.services.access import AccessService

UserDep = Callable[..., Awaitable[UserDataset]]


@inject
async def get_current_user(
    access: FromDishka[AccessService],
    x_api_token: str | None = Header(default=None, description='API token returned by login/register'),
) -> UserDataset:
    return await access.user_by_token(x_api_token or '')


CurrentUser = UserDataset
current_user = Depends(get_current_user)
