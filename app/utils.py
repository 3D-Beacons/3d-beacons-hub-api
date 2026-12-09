import asyncio
import functools
import os
import re
import time

import httpx
from fastapi import HTTPException
from starlette.requests import Request

from app import logger
from app.version import __major__version__

REQUEST_TIMEOUT = 5


def validate_provider_value(provider, supported_providers):
    """Reject provider filters that do not identify a configured provider."""
    if provider is not None and provider not in supported_providers:
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported provider: {provider}",
        )


async def reject_unknown_query_params(request: Request):
    """Reject query keys that are not declared by the matched endpoint."""
    route = request.scope.get("route")
    declared = {
        parameter.alias
        for parameter in getattr(getattr(route, "dependant", None), "query_params", [])
    }
    unknown = sorted(set(request.query_params.keys()) - declared)
    if unknown:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Unsupported query parameter(s)",
                "unsupported_parameters": unknown,
            },
        )


def _log_request_error(url: str, error: Exception, fallback: str):
    """Log transport failures as one line without an exception traceback."""
    request_url = " ".join(str(url).split())
    error_message = " ".join(str(error).split()) or fallback
    logger.error(
        "Outbound request failed url=%s error=%s: %s",
        request_url,
        type(error).__name__,
        error_message,
    )


def timeit(fn):
    def wrapper(*args, **kwargs):
        start = time.time()
        result = fn(*args, **kwargs)
        end = time.time()
        logger.info(f"{fn.__name__} took {end - start} seconds")
        logger.info(args)
        return result

    return wrapper


# @timeit
async def request_get(url: str):
    """Makes an HTTP/HTTPS request and returns a response.

    Args:
        url (str): A request URL.

    Returns:
        Response: A Response object.
    """
    response = None
    async with httpx.AsyncClient() as client:
        try:
            response = await client.get(url, timeout=REQUEST_TIMEOUT)
        except httpx.TimeoutException as exc:
            _log_request_error(url, exc, "request timed out")
        except httpx.HTTPError as exc:
            _log_request_error(url, exc, "HTTP transport error")
        except Exception as exc:
            _log_request_error(url, exc, "unexpected request error")
        finally:
            await client.aclose()
            return response


async def request_post(url: str, data):
    response = None
    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(url, timeout=REQUEST_TIMEOUT, data=data)
        except httpx.TimeoutException as exc:
            _log_request_error(url, exc, "request timed out")
        except httpx.HTTPError as exc:
            _log_request_error(url, exc, "HTTP transport error")
        except Exception as exc:
            _log_request_error(url, exc, "unexpected request error")
        finally:
            await client.aclose()
            return response


async def send_async_requests(endpoints):
    tasks = [asyncio.create_task(request_get(call)) for call in endpoints]
    return await asyncio.gather(*tasks)


def get_final_service_url(*parts):
    """Returns a final service URL, handling existing query parameters."""
    url = "/".join(parts)
    url = re.sub(r"([^:])//", r"\1/", url)

    # remove / before query params
    url = url.replace("/?", "?")

    # Check if there is already a query string
    if "?" in url:
        return url + f"&version={__major__version__}"
    else:
        return url + f"?version={__major__version__}"


def clean_args():
    def wrapper(func):
        @functools.wraps(func)
        def inner(*args, **kwargs):
            cleaned_args = []
            for x in args:
                if x and not isinstance(x, str):
                    x = str(x)
                cleaned_args.append(x.strip(" ") if x else x)
            return func(*cleaned_args, **kwargs)

        return inner

    return wrapper


def include_in_schema() -> bool:
    """Returns if the endpoint should be included in the OpenAPI schema.
    Returns:
        bool: True if ENVIRONMENT envvar is not PROD or not set, otherwise False.
    """
    env = os.environ.get("ENVIRONMENT", None)

    if env == "DEV" or env == "dev":
        return True
    return False
