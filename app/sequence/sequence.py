import re
from typing import List, Optional
from urllib.parse import urlencode

import pydantic
from celery.result import AsyncResult
from fastapi import Depends, HTTPException
from fastapi.params import Query
from fastapi.routing import APIRouter
from starlette.responses import JSONResponse
from starlette.status import (
    HTTP_200_OK,
    HTTP_202_ACCEPTED,
    HTTP_400_BAD_REQUEST,
    HTTP_404_NOT_FOUND,
)

from app import logger
from app.config import get_base_service_url, get_services
from app.constants import PROTEIN_SEQUENCE_PATTERN
from app.constants import (
    JOB_FAILED_ERROR_MESSAGE,
    JOB_SUBMISSION_ERROR_MESSAGE,
    SEARCH_IN_PROGRESS_MESSAGE,
)
from app.exception import (
    JobNotFoundException,
    JobResultsNotFoundException,
    RequestSubmissionException,
)
from app.sequence.helper import (
    generate_hash,
    handle_no_job_error,
    submit_sequence_search_job,
)
from app.sequence.schema import (
    Entry,
    JobSubmissionErrorMessage,
    NoJobFoundMessage,
    SearchAccession,
    SearchInProgressMessage,
    SearchSuccessMessage,
    Sequence,
    SequenceIdType,
    SequenceOverview,
    SequenceSummary,
)
from app.utils import (
    get_final_service_url,
    reject_unknown_query_params,
    send_async_requests,
)
from worker.cache.utils import (
    clear_celery_task_id,
    clear_jobdispatcher_id,
    get_celery_task_id,
    get_jobdispatcher_id,
    set_celery_task_id,
    set_jobdispatcher_id,
)
from worker.worker import retrieve_result

sequence_route = APIRouter(dependencies=[Depends(reject_unknown_query_params)])


@sequence_route.post(
    "/search",
    status_code=HTTP_202_ACCEPTED,
    response_model=str,
    responses={
        HTTP_200_OK: {"model": SearchSuccessMessage},
        HTTP_202_ACCEPTED: {"model": SearchSuccessMessage},
        HTTP_400_BAD_REQUEST: {"model": JobSubmissionErrorMessage},
    },
    tags=["Sequence"],
    include_in_schema=True,
)
async def search(sequence: Sequence):
    hashed_sequence = generate_hash(sequence.sequence)

    try:
        jdispatcher_id = get_jobdispatcher_id(hashed_sequence)
    except JobNotFoundException:
        jdispatcher_id = None

    if jdispatcher_id:
        return JSONResponse(
            content={"job_id": hashed_sequence}, status_code=HTTP_200_OK
        )

    try:
        jdispatcher_id = await submit_sequence_search_job(sequence.sequence)
    except RequestSubmissionException:
        return JSONResponse(
            content={"message": JOB_SUBMISSION_ERROR_MESSAGE},
            status_code=HTTP_400_BAD_REQUEST,
        )

    logger.debug(f"Sequence {sequence.sequence} submitted to search engine")

    set_jobdispatcher_id(hashed_sequence, jdispatcher_id)

    # submit the task to celery
    result_task = retrieve_result.delay(jdispatcher_id, hashed_sequence)

    set_celery_task_id(hashed_sequence, result_task)

    return JSONResponse(
        status_code=HTTP_202_ACCEPTED,
        content={"job_id": hashed_sequence},
    )


@sequence_route.get(
    "/result",
    status_code=HTTP_200_OK,
    response_model=List[SearchAccession],
    responses={
        HTTP_200_OK: {"model": List[SearchAccession]},
        HTTP_202_ACCEPTED: {"model": SearchInProgressMessage},
        HTTP_400_BAD_REQUEST: {"model": NoJobFoundMessage},
    },
    tags=["Sequence"],
    include_in_schema=True,
)
async def result(
    job_id: str,
):
    celery_job_id = None

    try:
        celery_job_id = get_celery_task_id(hashed_sequence=job_id)
        if not celery_job_id:
            return await handle_no_job_error(job_id)

    except JobNotFoundException:
        return await handle_no_job_error(job_id)

    try:
        celery_job = AsyncResult(celery_job_id)

        if celery_job.status == "SUCCESS":
            result = celery_job.get()

            if not result:
                return JSONResponse(
                    status_code=HTTP_404_NOT_FOUND,
                    content={},
                )
            else:
                return [x for x in result.values()]

        elif celery_job.status in ["STARTED", "PENDING"]:
            return JSONResponse(
                status_code=HTTP_202_ACCEPTED,
                content={"message": SEARCH_IN_PROGRESS_MESSAGE},
            )
        elif celery_job.status == "FAILURE":
            clear_celery_task_id(hashed_sequence=job_id)
            clear_jobdispatcher_id(hashed_sequence=job_id)

            return JSONResponse(
                status_code=HTTP_400_BAD_REQUEST,
                content={"message": JOB_FAILED_ERROR_MESSAGE},
            )

    except JobResultsNotFoundException:
        return await handle_no_job_error(job_id)


@sequence_route.get(
    "/summary",
    summary="Sequence Summary",
    description="Retrieve a summary of experimentally determined and predicted"
    "structure models available for a sequence.",
    response_model=SequenceSummary,
    tags=["Sequence"],
)
async def sequence_summary_api(
    id: str = Query(
        ...,
        pattern=r"^[A-Za-z0-9]+$",
        description="Identifier for the type specified in the type parameter",
    ),
    type: Optional[SequenceIdType] = Query(
        SequenceIdType.SEQUENCE, description="Type of the identifier"
    ),
):
    """
    Retrieve a summary of experimentally determined and predicted structure "
    "models available for a sequence.
    """
    if type == SequenceIdType.SEQUENCE:
        if not re.fullmatch(PROTEIN_SEQUENCE_PATTERN, id):
            raise HTTPException(status_code=422, detail="Invalid protein sequence")
    elif type == SequenceIdType.CRC64 and not re.fullmatch(r"[A-Fa-f0-9]{16}", id):
        raise HTTPException(status_code=422, detail="Invalid CRC64 checksum")
    elif type == SequenceIdType.MD5 and not re.fullmatch(r"[A-Fa-f0-9]{32}", id):
        raise HTTPException(status_code=422, detail="Invalid MD5 checksum")

    result = await fetch_sequence_summary(id, type)
    if result is None:
        return JSONResponse(
            status_code=HTTP_404_NOT_FOUND,
            content={},
        )
    return result


async def fetch_sequence_summary(
    id: str,
    type: Optional[SequenceIdType] = SequenceIdType.SEQUENCE,
) -> Optional[SequenceSummary]:
    services = get_services(service_type="sequence")
    calls = []
    for service in services:
        base_url = get_base_service_url(service["provider"])
        final_url = get_final_service_url(
            base_url,
            service["accessPoint"],
            f"?{urlencode({'id': id, 'type': type.value})}",
        )
        calls.append(final_url)

    result = await send_async_requests(calls)
    final_result = []

    for x in result:
        if x and x.status_code == HTTP_200_OK:
            try:
                final_result.append(dict(x.json()))
            except Exception:
                logger.error(f"Error parsing response from {x.url}")

    if not final_result:
        return None

    final_structures: List[SequenceOverview] = []
    entry: Entry = None

    for item in final_result:
        # Remove erroneous responses
        try:
            SequenceOverview(**item["structures"][0])
            entry = Entry(**item["entry"])
            final_structures.extend(item["structures"])
        except pydantic.ValidationError:
            provider = item["structures"][0].get("provider")
            if provider:
                logger.warning(
                    f"{provider} returned an erroneous response for "
                    f"{id} with type {type.value}"
                )
        except Exception:
            pass

    if not final_structures:
        return None

    api_result: SequenceSummary = SequenceSummary(
        **{"entry": entry, "structures": final_structures}
    )

    return api_result
