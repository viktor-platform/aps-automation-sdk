import json
from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

import aps_automation_sdk as sdk
from aps_automation_sdk import core


def response(status: int, payload: dict[str, object] | str | None = None) -> requests.Response:
    result = requests.Response()
    result.status_code = status
    result.url = "https://developer.api.autodesk.com/test"
    result._content = json.dumps(payload).encode()
    return result


@pytest.mark.parametrize("acc", [False, True])
def test_download_encodes_the_output_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, acc: bool,
) -> None:
    object_key = "results/café #1%2F.json"
    if acc:
        output = sdk.ActivityOutputParameterAcc(
            name="result", localName="result.json", verb="put", description="Result",
            project_id="project", folder_id="folder", file_name="result.json",
        )
        output._storage_id = f"urn:adsk.objects:os.object:bucket/{object_key}"
    else:
        output = sdk.ActivityOutputParameter(
            name="result", localName="result.json", verb="put", description="Result",
            bucketKey="bucket", objectKey=object_key,
        )
    signed_url = "https://storage.example/result"
    request = Mock(side_effect=[response(200, {"url": signed_url}), response(200, {"rated": 56})])
    monkeypatch.setattr(core.requests, "get", request)

    path = tmp_path / "result.json"
    output.download_to(str(path), "test-token")

    assert request.call_args_list[0].kwargs["url"] == (
        f"{core.OSS_V2_BASE_URL}/buckets/bucket/objects/"
        "results%2Fcaf%C3%A9%20%231%252F.json/signeds3download"
    )
    assert request.call_args.args == (signed_url,)
    assert json.loads(path.read_text()) == {"rated": 56}
    assert core.dowload_from_signed_url is core.download_from_signed_url


@pytest.mark.parametrize("delete", [sdk.delete_activity, sdk.delete_appbundle])
def test_missing_ok_only_ignores_404(
    monkeypatch: pytest.MonkeyPatch, delete: Callable[..., int],
) -> None:
    request = Mock(side_effect=[response(404), response(404), response(403), response(204)])
    monkeypatch.setattr(core.requests, "delete", request)

    with pytest.raises(requests.HTTPError):
        delete("resource", "test-token")
    assert delete("resource", "test-token", missing_ok=True) == 404
    with pytest.raises(requests.HTTPError):
        delete("resource", "test-token", missing_ok=True)
    assert delete("resource", "test-token", missing_ok=True) == 204


@pytest.fixture
def activity() -> sdk.Activity:
    return sdk.Activity(
        id="CheckModel", parameters=[], engine="Autodesk.Revit+2024",
        appbundle_full_name="app.CheckModel+dev", description="Check model", alias="dev",
        commandLine=["command"],
    )


def test_deploy_creates_activity_and_alias_on_first_run(
    monkeypatch: pytest.MonkeyPatch, activity: sdk.Activity,
) -> None:
    post = Mock(side_effect=[response(200, {"version": 1}), response(200, {"version": 1})])
    monkeypatch.setattr(core.requests, "post", post)

    assert activity.deploy("test-token", update_existing=True) is None
    assert post.call_args_list[0].kwargs["json"] == activity.to_api_dict()
    assert post.call_args_list[1].kwargs["json"] == {"id": "dev", "version": 1}


@pytest.mark.parametrize("alias_exists", [True, False])
def test_redeploy_creates_version_and_moves_or_creates_alias(
    monkeypatch: pytest.MonkeyPatch, activity: sdk.Activity, alias_exists: bool,
) -> None:
    responses = [response(409), response(200, {"version": 4})]
    if not alias_exists:
        responses.append(response(200, {"version": 4}))
    post = Mock(side_effect=responses)
    patch = Mock(return_value=response(200 if alias_exists else 404))
    monkeypatch.setattr(core.requests, "post", post)
    monkeypatch.setattr(core.requests, "patch", patch)

    activity.deploy("test-token", update_existing=True)

    version_request = post.call_args_list[1]
    assert version_request.args == (f"{core.DA_BASE_URL}/activities/CheckModel/versions",)
    assert version_request.kwargs["json"] == {
        key: value for key, value in activity.to_api_dict().items() if key != "id"
    }
    assert patch.call_args.args == (f"{core.DA_BASE_URL}/activities/CheckModel/aliases/dev",)
    assert patch.call_args.kwargs["json"] == {"version": 4}
    if not alias_exists:
        assert post.call_args.kwargs["json"] == {"id": "dev", "version": 4}


def test_redeploy_recovers_if_another_request_creates_alias(
    monkeypatch: pytest.MonkeyPatch, activity: sdk.Activity,
) -> None:
    monkeypatch.setattr(core.requests, "post", Mock(side_effect=[
        response(409), response(200, {"version": 4}), response(409),
    ]))
    patch = Mock(side_effect=[response(404), response(200)])
    monkeypatch.setattr(core.requests, "patch", patch)

    activity.deploy("test-token", update_existing=True)

    assert patch.call_count == 2
    assert patch.call_args.kwargs["json"] == {"version": 4}


@pytest.mark.parametrize(("status", "update_existing"), [(409, False), (403, True)])
def test_deploy_preserves_http_error_on_non_update_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    activity: sdk.Activity, status: int, update_existing: bool,
) -> None:
    failed = response(status, {"message": "APS rejected the activity"})
    post = Mock(return_value=failed)
    monkeypatch.setattr(core.requests, "post", post)

    with pytest.raises(requests.HTTPError, match="CheckModel") as error:
        activity.deploy("test-token", update_existing=update_existing)

    assert error.value.response is failed
    assert post.call_count == 1
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("signed", [False, True])
def test_submission_counts_combined_inline_json_as_serialized(
    monkeypatch: pytest.MonkeyPatch, signed: bool,
) -> None:
    request = Mock(return_value=response(200, {"id": "workitem"}))
    monkeypatch.setattr(core.requests, "post", request)
    submit = core.run_public_work_item if signed else core.run_work_item
    signing_args = ("signature",) if signed else ()
    first = sdk.ActivityJsonParameter(
        name="first", localName="first.json", verb="get", description="First",
        content={"text": "é" * 5000},
    ).work_item_arg()
    second = {"second": first["first"]}

    assert submit("test-token", "app.CheckModel+dev", first, *signing_args) == {"id": "workitem"}
    request.reset_mock()
    with pytest.raises(ValueError, match="Upload the JSON file to OSS"):
        submit("test-token", "app.CheckModel+dev", {**first, **second}, *signing_args)
    request.assert_not_called()


@pytest.mark.parametrize("profile", ["example-app", {"nickname": "example-app"}])
def test_get_nickname_accepts_aps_response_formats(
    monkeypatch: pytest.MonkeyPatch, profile: str | dict[str, str],
) -> None:
    monkeypatch.setattr(core.requests, "get", Mock(return_value=response(200, profile)))
    assert sdk.get_nickname("test-token") == core.get_nickname("test-token") == "example-app"
