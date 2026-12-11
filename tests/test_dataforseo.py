from __future__ import annotations

import base64
import io
import json
import urllib.request
from collections.abc import Callable
from typing import Any

import pytest

from planning.dataforseo import (
    KEYWORD_IDEAS_URL,
    SERP_ORGANIC_URL,
    DataForSEOAPIError,
    DataForSEOConfigError,
    FakeDataForSEOClient,
    HttpDataForSEOClient,
    KeywordIdea,
    SerpResult,
)


class _FakeHTTPResponse(io.BytesIO):
    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def _make_opener(
    captured_requests: list[urllib.request.Request],
    response_payload: dict[str, Any],
) -> Callable[[urllib.request.Request, float], _FakeHTTPResponse]:
    def _opener(request: urllib.request.Request, timeout: float) -> _FakeHTTPResponse:
        captured_requests.append(request)
        encoded = json.dumps(response_payload).encode("utf-8")
        return _FakeHTTPResponse(encoded)

    return _opener


def test_http_client_from_env_requires_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATAFORSEO_LOGIN", raising=False)
    monkeypatch.delenv("DATAFORSEO_PASSWORD", raising=False)

    with pytest.raises(DataForSEOConfigError):
        HttpDataForSEOClient.from_env()


def test_http_client_fetch_keyword_ideas_request_and_parsing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATAFORSEO_LOGIN", "test_user@example.com")
    monkeypatch.setenv("DATAFORSEO_PASSWORD", "secret_pass_123")

    captured: list[urllib.request.Request] = []
    api_response: dict[str, Any] = {
        "status_code": 20000,
        "tasks": [
            {
                "status_code": 20000,
                "status_message": "Ok.",
                "result": [
                    {
                        "keyword": "dental implants austin",
                        "keyword_info": {
                            "search_volume": 1300,
                            "cpc": 8.45,
                            "competition": 0.72,
                        },
                        "keyword_properties": {
                            "keyword_difficulty": 41,
                        },
                        "search_intent_info": {
                            "main_intent": "commercial",
                        },
                    },
                    {
                        "keyword": "root canal recovery time",
                        "keyword_info": {
                            "search_volume": 880,
                            "cpc": None,
                            "competition": None,
                        },
                        "keyword_properties": None,
                        "search_intent_info": {
                            "main_intent": "informational",
                        },
                    },
                ],
            }
        ],
    }

    client = HttpDataForSEOClient.from_env(opener=_make_opener(captured, api_response))
    ideas = client.fetch_keyword_ideas(
        ["dental implants", "root canal"],
        location_name="Austin,Texas,United States",
        limit=25,
    )

    assert len(captured) == 1
    req = captured[0]
    assert req.full_url == KEYWORD_IDEAS_URL
    assert req.get_method() == "POST"
    assert req.get_header("Content-type") == "application/json"

    expected_token = base64.b64encode(b"test_user@example.com:secret_pass_123").decode("ascii")
    assert req.get_header("Authorization") == f"Basic {expected_token}"

    assert isinstance(req.data, bytes)
    sent_body = json.loads(req.data.decode("utf-8"))
    assert sent_body == [
        {
            "keywords": ["dental implants", "root canal"],
            "location_name": "Austin,Texas,United States",
            "language_name": "English",
            "limit": 25,
            "order_by": ["keyword_info.search_volume,desc"],
        }
    ]

    assert ideas == [
        KeywordIdea(
            keyword="dental implants austin",
            search_volume=1300,
            cpc=8.45,
            competition=0.72,
            keyword_difficulty=41,
            main_intent="commercial",
        ),
        KeywordIdea(
            keyword="root canal recovery time",
            search_volume=880,
            cpc=None,
            competition=None,
            keyword_difficulty=None,
            main_intent="informational",
        ),
    ]


def test_http_client_fetch_serp_results_filters_organic_items() -> None:
    captured: list[urllib.request.Request] = []
    api_response: dict[str, Any] = {
        "status_code": 20000,
        "tasks": [
            {
                "status_code": 20000,
                "status_message": "Ok.",
                "result": [
                    {
                        "items": [
                            {
                                "type": "paid",
                                "rank_absolute": 1,
                                "domain": "ads.example.com",
                                "title": "Sponsored Ad",
                                "url": "https://ads.example.com",
                                "description": "Ad copy",
                            },
                            {
                                "type": "organic",
                                "rank_absolute": 2,
                                "domain": "austindental.example.com",
                                "title": "Dental Implants in Austin",
                                "url": "https://austindental.example.com/implants",
                                "description": "Same-day implant consultations.",
                            },
                            {
                                "type": "people_also_ask",
                                "rank_absolute": 3,
                                "items": [],
                            },
                            {
                                "type": "organic",
                                "rank_absolute": 4,
                                "domain": "ada.org",
                                "title": "Implants - MouthHealthy",
                                "url": "https://www.ada.org/implants",
                                "description": "ADA patient overview.",
                            },
                        ]
                    }
                ],
            }
        ],
    }

    client = HttpDataForSEOClient(
        login="user",
        password="password",
        opener=_make_opener(captured, api_response),
    )
    results = client.fetch_serp_results(
        "dental implants austin",
        location_name="Austin,Texas,United States",
        depth=10,
    )

    assert len(captured) == 1
    req = captured[0]
    assert req.full_url == SERP_ORGANIC_URL
    assert isinstance(req.data, bytes)
    sent_body = json.loads(req.data.decode("utf-8"))
    assert sent_body == [
        {
            "keyword": "dental implants austin",
            "location_name": "Austin,Texas,United States",
            "language_code": "en",
            "device": "desktop",
            "depth": 10,
        }
    ]

    assert results == [
        SerpResult(
            rank_absolute=2,
            domain="austindental.example.com",
            title="Dental Implants in Austin",
            url="https://austindental.example.com/implants",
            description="Same-day implant consultations.",
        ),
        SerpResult(
            rank_absolute=4,
            domain="ada.org",
            title="Implants - MouthHealthy",
            url="https://www.ada.org/implants",
            description="ADA patient overview.",
        ),
    ]


def test_http_client_raises_on_non_20000_task_status() -> None:
    captured: list[urllib.request.Request] = []
    api_response: dict[str, Any] = {
        "status_code": 20000,
        "tasks": [
            {
                "status_code": 40501,
                "status_message": "Invalid Field: location_name.",
                "result": None,
            }
        ],
    }

    client = HttpDataForSEOClient(
        login="user",
        password="password",
        opener=_make_opener(captured, api_response),
    )

    with pytest.raises(DataForSEOAPIError) as exc_info:
        client.fetch_keyword_ideas(
            ["dental implants"],
            location_name="InvalidLocation",
        )

    assert exc_info.value.status_code == 40501
    assert "Invalid Field" in exc_info.value.status_message


def test_fake_dataforseo_client_returns_sorted_ideas_and_records_calls() -> None:
    low = KeywordIdea(keyword="teeth cleaning cost", search_volume=320)
    high = KeywordIdea(keyword="emergency dentist austin", search_volume=1900)
    serp = [
        SerpResult(
            rank_absolute=1,
            domain="clinic.example.com",
            title="24/7 Emergency Dentist in Austin",
            url="https://clinic.example.com/emergency",
            description="Immediate toothache relief.",
        )
    ]

    fake = FakeDataForSEOClient(
        keyword_ideas=[low, high],
        serp_results={"emergency dentist austin": serp},
    )

    ideas = fake.fetch_keyword_ideas(
        ["emergency dentist"],
        location_name="Austin, TX",
        limit=1,
    )
    assert ideas == [high]
    assert len(fake.keyword_idea_calls) == 1

    fetched_serp = fake.fetch_serp_results(
        "Emergency Dentist Austin",
        location_name="Austin, TX",
    )
    assert fetched_serp == serp
    assert len(fake.serp_calls) == 1
