import requests
import time
import logging
import os
import math
from dataclasses import dataclass
from typing import Annotated, Any, Callable, Literal, TypedDict, get_args
from requests.compat import json
from .dsl import RegisterBundleResponse, UploadParameters, GetSignedS3UrlsResponse, CompleteUploadRequest


APS_BASE_URL = "https://developer.api.autodesk.com"
OSS_V2_BASE_URL = f"{APS_BASE_URL}/oss/v2"
OSS_V4_BASE_URL = f"{APS_BASE_URL}/oss/v4"
MD_BASE_URL = f"{APS_BASE_URL}/modelderivative/v2" 
DA_BASE_URL = f"{APS_BASE_URL}/da/us-east/v3" 
AUTH_URL = f"{APS_BASE_URL}/authentication/v2/token"
FORGEAPPS_ME_URL = f"{DA_BASE_URL}/forgeapps/me"
_WORK_ITEM_PAYLOAD_LIMIT_BYTES = 64 * 1024

AutomationEngine = Literal["AutoCAD", "Revit", "Inventor", "Fusion", "3dsMax"]


class EngineQueueStats(TypedDict):
    p50QueueTimeMs: float
    p95QueueTimeMs: float


KnownWorkItemStatus = Literal[
    "pending",
    "inprogress",
    "success",
    "failedDownload",
    "failedInstructions",
    "failedUpload",
    "failedLimitProcessingTime",
    "cancelled",
]
PollCallback = Callable[["WorkItemPollEvent"], None]


@dataclass(frozen=True)
class WorkItemPollEvent:
    workitem_id: str
    status: str
    elapsed_seconds: int
    max_wait_seconds: int
    report_url: str | None
    is_terminal: bool
    approximate_queue_position: int | None = None


def get_engine_queue_stats(
    engine: AutomationEngine, token: str, *, timeout: float = 30,
) -> EngineQueueStats:
    """Get engine queue wait percentiles for the last five minutes.

    APS returns p50QueueTimeMs and p95QueueTimeMs in milliseconds. A value of
    -1.0 means no recent data. Use an engine name without a version. This Beta
    endpoint describes the shared engine queue. It is not a job wait estimate.
    Preserve the response, including additional fields, for API compatibility.
    """
    if engine not in get_args(AutomationEngine):
        raise ValueError("engine must be one of: AutoCAD, Revit, Inventor, Fusion, 3dsMax")

    response = requests.get(
        f"{DA_BASE_URL}/health/{engine}/stats",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        timeout=timeout,
    )
    response.raise_for_status()
    return response.json()


def get_nickname(token: str) -> str:
    """
    Get the nickname (owner/qualifier) for the current APS account.
    This is the prefix used for AppBundles and Activities.
    Returns the nickname string directly.
    """
    r = requests.get(
        FORGEAPPS_ME_URL,
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        timeout=30,
    )
    r.raise_for_status()
    response_data = r.json()
    if isinstance(response_data, dict):
        return response_data["nickname"]
    return response_data

def get_signed_s3_upload(
        bucketKey: Annotated[str, "Unique Name you assign to a bucket, Possible values: -_.a-z0-9 (between 3-128 characters in length"],
        objectKey: Annotated[str, "URL-encoded object key to create signed URL for, basicallythenameofthefile"],
        token: Annotated[str, "2Lo Token"]
)->GetSignedS3UrlsResponse:
    """
    We need to check the encoded url part of this!
    """
    url = f"{OSS_V2_BASE_URL}/buckets/{bucketKey}/objects/{objectKey}/signeds3upload"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    r = requests.get(url, headers=headers, timeout=30)
    r.raise_for_status()
    response = r.json()
    return GetSignedS3UrlsResponse.model_validate(response)

def put_to_signed_url(signed_url: str, file_path: str) -> int:
    """
    Returns HTTP status code, 200 or 201 indicates success
    """
    with open(file_path, "rb") as f:
        r = requests.put(
            signed_url,
            data=f,
            headers={"Content-Type": "application/octet-stream"},
            timeout=120
        )
        r.raise_for_status()
        return r.status_code

def complete_signed_s3_upload(
        bucketKey: Annotated[str, "Unique Name of the bocket"],
        objectKey: Annotated[str, "URL-encoded object key to create signed URL for, basicallythenameofthefile"],
        uploadKey: Annotated[str, "UploadKey "],
        token: Annotated[str, "2Lo Token"]
    ) -> CompleteUploadRequest:
    url = f"{OSS_V2_BASE_URL}/buckets/{bucketKey}/objects/{objectKey}/signeds3upload"
    payload = {"uploadKey": uploadKey}
    header = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    r = requests.post(url, headers=header, json=payload, timeout=30)
    r.raise_for_status()
    return CompleteUploadRequest.model_validate(r.json())

def build_oss_urn(
        bucketKey:Annotated[str, "Unique Name of the bucket"],
        objectKey: Annotated[str, "URL-encode object key"]
    ) -> str:
    return f"urn:adsk.objects:os.object:{bucketKey}/{objectKey}"


def register_appbundle(
        appBundleId: Annotated[str, "Name of AppBundle Only alphanumeric characters and _ (underscore) are allowed."],
        engine: Annotated[str, "Engine to be use in the Automation api e.g'Autodesk.Revit+2021'"],
        description: Annotated[str, "App bundle description"],
        token: Annotated[str, "2Lo Token"]
)->RegisterBundleResponse:
    url = f"{DA_BASE_URL}/appbundles" 
    payload = {"id": appBundleId, "engine": engine, "description":description}
    header = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    r = requests.post(url, headers=header, json=payload, timeout=30)
    r.raise_for_status()
    return RegisterBundleResponse(**r.json())

def upload_appbundle(upload_parameters: UploadParameters, zip_path: str) -> Annotated[int, "Status Code e.g 200"]:
    with open(zip_path, "rb") as f:
        files = {**upload_parameters.formData.model_dump(by_alias=True, exclude_none=True), 'file': (os.path.basename(zip_path), f, "application/octet-stream")}
        r = requests.post(upload_parameters.endpointURL, files=files, timeout=60)
    r.raise_for_status()
    return r.status_code

def create_appbundle_alias(
    app_id: str, alias_id: str, version: int, token: str
) -> dict[str, Any]:
    """
    Create an alias for an AppBundle version.
    """
    url = f"{DA_BASE_URL}/appbundles/{app_id}/aliases"
    payload = {"version": version, "id": alias_id}
    header = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    r = requests.post(
        url,
        headers=header,
        json=payload,
        timeout=30,
    )
    r.raise_for_status()
    return r.json()

def get_signed_s3_download(
        bucketKey: Annotated[str, "Unique name of the bucket"],
        objectKey: Annotated[str, "URL-encoded object key"],
        token: Annotated[str, "2Lo Token"]
) -> dict[str, Any]:
    url = f"{OSS_V2_BASE_URL}/buckets/{bucketKey}/objects/{objectKey}/signeds3download"
    header = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    r = requests.get(url=url, headers=header, timeout=30)
    r.raise_for_status()
    return r.json()

def download_from_signed_url(signed_url: str, output_path: str) -> int:
    """Download an OSS object from its signed URL."""
    r = requests.get(signed_url, timeout=120)
    r.raise_for_status()
    
    with open(output_path, "wb") as f:
        f.write(r.content)
    
    return r.status_code


dowload_from_signed_url = download_from_signed_url


def create_activity_alias(
    activity_id: str, alias_id: str, version: int, token: str
) -> dict[str, Any]:
    """
    Create an alias for an Activity version.
    """
    url = f"{DA_BASE_URL}/activities/{activity_id}/aliases"
    payload = {"version": version, "id": alias_id}
    r = requests.post(
        url,
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json=payload,
        timeout=30,
    )
    r.raise_for_status()
    return r.json()


def create_activity(
    token: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    url = f"{DA_BASE_URL}/activities"
    r = requests.post(url, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, json=payload, timeout=30)
    try:
        r.raise_for_status()
    except requests.HTTPError as exc:
        raise requests.HTTPError(
            f"Could not create APS activity {payload.get('id')!r}. {exc}",
            response=r,
            request=r.request,
        ) from exc
    return r.json()


def create_activity_version(activity_id: str, payload: dict[str, Any], token: str) -> int:
    """Create a version of an existing activity and return its version number."""
    version_payload = payload.copy()
    version_payload.pop("id", None)
    r = requests.post(
        f"{DA_BASE_URL}/activities/{activity_id}/versions",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json=version_payload,
        timeout=30,
    )
    r.raise_for_status()
    return r.json()["version"]


def move_or_create_activity_alias(activity_id: str, alias_id: str, version: int, token: str) -> None:
    """Move an alias to a new version or create it if it is missing."""
    url = f"{DA_BASE_URL}/activities/{activity_id}/aliases/{alias_id}"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    r = requests.patch(url, headers=headers, json={"version": version}, timeout=30)
    if r.status_code == 404:
        try:
            create_activity_alias(activity_id, alias_id, version, token)
            return
        except requests.HTTPError as exc:
            if exc.response is None or exc.response.status_code != 409:
                raise
        r = requests.patch(url, headers=headers, json={"version": version}, timeout=30)
    r.raise_for_status()


def _submit_work_item(payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    for argument in payload["arguments"].values():
        url = argument.get("url") if isinstance(argument, dict) else None
        if isinstance(url, str) and url.startswith("data:application/json"):
            size = len(json.dumps(payload, allow_nan=False).encode("utf-8"))
            if size > _WORK_ITEM_PAYLOAD_LIMIT_BYTES:
                raise ValueError(
                    f"Work item payload is {size} bytes. The APS limit is "
                    f"{_WORK_ITEM_PAYLOAD_LIMIT_BYTES} bytes. "
                    "Upload the JSON file to OSS and use an OSS input parameter."
                )
            break

    r = requests.post(f"{DA_BASE_URL}/workitems", headers=headers, json=payload, timeout=30)
    r.raise_for_status()
    return r.json()


def run_work_item(token: str, full_activity_alias: str, work_item_args: dict[str,Any]):
    payload = {
        "activityId": full_activity_alias,
        "arguments": work_item_args 
    }
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    return _submit_work_item(payload, headers)

def run_public_work_item(token: str, full_activity_alias: str, work_item_args: dict[str,Any], signature: str):
    payload = {
        "activityId": full_activity_alias,
        "arguments": work_item_args,
        "signatures": {
            "activityId": signature,
            "workItem": signature
        }
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "x-ads-workitem-signature": signature,
    }
    return _submit_work_item(payload, headers)



def get_workitem_status(workitem_id: str, token: str, *, timeout: float = 30) -> dict[str, Any]:
    """
    Get the current status and report URL for a WorkItem.
    """
    url = f"{DA_BASE_URL}/workitems/{workitem_id}"
    r = requests.get(
        url,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        timeout=timeout,
    )
    r.raise_for_status()
    return r.json()


def is_terminal_workitem_status(status: str) -> bool:
    normalized = status.strip().lower()
    return normalized == "success" or normalized == "cancelled" or normalized.startswith("failed")


def poll_workitem_status(
    workitem_id: str,
    token: str,
    max_wait: int = 600,
    interval: int = 10,
    on_event: PollCallback | None = None,
) -> dict[str, Any]:
    """Poll until completion or the client wait deadline.

    Include HTTP and callback time in the wait. Return the last status when the
    deadline expires. A zero wait makes one status request without sleeping.
    Each HTTP timeout limits socket waits; it is not a total request duration.
    Callback events include the approximate queue position while pending, if
    APS returns a positive integer. This Beta field can be absent or null.
    """
    if not math.isfinite(max_wait) or max_wait < 0:
        raise ValueError("max_wait must be finite and zero or greater")
    if not math.isfinite(interval) or interval <= 0:
        raise ValueError("interval must be finite and greater than zero")

    start = time.monotonic()
    deadline = start + max_wait
    status_resp: dict[str, Any] = {}
    logging.info("Polling work item status, id=%s", workitem_id)

    first_request = True
    while True:
        remaining = deadline - time.monotonic()
        if not first_request and remaining <= 0:
            break
        request_timeout = min(30, remaining) if remaining > 0 else 30
        status_resp = get_workitem_status(workitem_id, token, timeout=request_timeout)
        first_request = False
        status = str(status_resp.get("status", ""))
        is_terminal = is_terminal_workitem_status(status)
        elapsed = int(time.monotonic() - start)

        if on_event:
            queue_position = status_resp.get("approximateQueuePosition")
            if (
                status.strip().lower() != "pending"
                or type(queue_position) is not int
                or queue_position < 1
            ):
                queue_position = None
            on_event(WorkItemPollEvent(
                workitem_id=workitem_id,
                status=status,
                elapsed_seconds=elapsed,
                max_wait_seconds=max_wait,
                report_url=status_resp.get("reportUrl"),
                is_terminal=is_terminal,
                approximate_queue_position=queue_position,
            ))
        logging.info("[%3ds] status=%s", elapsed, status)
        remaining = deadline - time.monotonic()
        if is_terminal or remaining <= 0:
            break
        time.sleep(min(interval, remaining))

    return status_resp
