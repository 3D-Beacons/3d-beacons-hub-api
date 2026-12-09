import httpx
import pytest

from app.config import get_base_service_url, get_services
from app.uniprot.uniprot import filter_on_checksum, get_first_entry_with_checksum
from app.utils import get_final_service_url, request_get, request_post
from app.version import __major__version__


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["get", "post"])
async def test_request_transport_error_logs_url_without_traceback(mocker, method):
    url = "https://provider.example/api/summary/P38398.json?range=1-10"
    error = httpx.ProxyError("503 Service Unavailable")
    client = mocker.MagicMock()
    client.__aenter__ = mocker.AsyncMock(return_value=client)
    client.__aexit__ = mocker.AsyncMock(return_value=False)
    client.aclose = mocker.AsyncMock()
    setattr(client, method, mocker.AsyncMock(side_effect=error))
    mocker.patch("app.utils.httpx.AsyncClient", return_value=client)
    error_log = mocker.patch("app.utils.logger.error")

    if method == "get":
        response = await request_get(url)
    else:
        response = await request_post(url, data={"query": "value"})

    assert response is None
    error_log.assert_called_once_with(
        "Outbound request failed url=%s error=%s: %s",
        url,
        "ProxyError",
        "503 Service Unavailable",
    )
    assert "exc_info" not in error_log.call_args.kwargs


def test_get_final_service_url():
    assert (
        get_final_service_url("http://example.com", "api", "v1")
        == f"http://example.com/api/v1?version={__major__version__}"
    )


def test_filter_on_checksum():
    in_list = [
        {"uniprot_entry": {"uniprot_checksum": "123"}},
        {"uniprot_entry": {"uniprot_checksum": "1234"}},
        {"uniprot_entry": {}},
    ]

    assert filter_on_checksum(in_list, "123") == [
        {"uniprot_entry": {"uniprot_checksum": "123"}}
    ]


def test_get_first_entry_with_checksum_valid():
    in_list = [
        {"uniprot_entry": {"ac": "P12345"}},
        {"uniprot_entry": {"ac": "P23456", "uniprot_checksum": "123"}},
        {"uniprot_entry": {"ac": "P34567", "uniprot_checksum": "123"}},
    ]

    assert get_first_entry_with_checksum(in_list) == {
        "ac": "P23456",
        "uniprot_checksum": "123",
    }


def test_get_first_entry_with_checksum_none():
    in_list = []

    assert not get_first_entry_with_checksum(in_list)


def test_get_first_entry_with_checksum_valid_no_checksum():
    in_list = [
        {"uniprot_entry": {"ac": "P12345"}},
        {"uniprot_entry": {"ac": "P23456"}},
        {"uniprot_entry": {"ac": "P34567"}},
    ]

    assert get_first_entry_with_checksum(in_list) == {"ac": "P12345"}


def test_get_services(mocker, registry):
    mocker.patch("app.config.read_data_file", return_value=registry)
    assert get_services(service_type="serviceOne") == [
        {
            "serviceType": "serviceOne",
            "provider": "providerOne",
            "accessPoint": "service/",
        },
        {
            "serviceType": "serviceOne",
            "provider": "providerTwo",
            "accessPoint": "service/v/",
        },
    ]


def test_get_services_exclude_provider(mocker, registry):
    mocker.patch("app.config.read_data_file", return_value=registry)
    assert get_services(service_type="serviceOne", exclude_provider="providerTwo") == [
        {
            "serviceType": "serviceOne",
            "provider": "providerOne",
            "accessPoint": "service/",
        },
    ]


def test_get_services_provider(mocker, registry):
    mocker.patch("app.config.read_data_file", return_value=registry)
    assert get_services(service_type="serviceOne", provider="providerOne") == [
        {
            "serviceType": "serviceOne",
            "provider": "providerOne",
            "accessPoint": "service/",
        },
    ]


def test_get_base_service_url(mocker, registry):
    mocker.patch("app.config.get_providers", return_value=registry["providers"])
    assert (
        get_base_service_url("providerOneId") == "https://providerOneDevBaseServiceUrl"
    )
