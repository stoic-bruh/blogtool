from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel

KEYWORD_IDEAS_URL = "https://api.dataforseo.com/v3/dataforseo_labs/google/keyword_ideas/live"
SERP_ORGANIC_URL = "https://api.dataforseo.com/v3/serp/google/organic/live/regular"


class DataForSEOError(Exception):
    """Base exception for DataForSEO client failures."""


class DataForSEOConfigError(DataForSEOError):
    """Raised when DataForSEO credentials or configuration are missing."""


class DataForSEOTransportError(DataForSEOError):
    """Raised when an HTTP transport or JSON decoding failure occurs."""


class DataForSEOAPIError(DataForSEOError):
    """Raised when DataForSEO returns a non-success HTTP or task status."""

    def __init__(self, status_code: int, status_message: str) -> None:
        self.status_code = status_code
        self.status_message = status_message
        super().__init__(f"DataForSEO API error ({status_code}): {status_message}")


class KeywordIdea(BaseModel, frozen=True):
    keyword: str
    search_volume: int = 0
    cpc: float | None = None
    competition: float | None = None
    keyword_difficulty: int | None = None
    main_intent: str | None = None


class SerpResult(BaseModel, frozen=True):
    rank_absolute: int
    domain: str
    title: str
    url: str
    description: str = ""


@runtime_checkable
class DataForSEOClient(Protocol):
    def fetch_keyword_ideas(
        self,
        keywords: Sequence[str],
        *,
        location_name: str,
        language_name: str = "English",
        limit: int = 50,
        location_code: int | None = None,
    ) -> list[KeywordIdea]: ...

    def fetch_serp_results(
        self,
        keyword: str,
        *,
        location_name: str,
        language_code: str = "en",
        depth: int = 10,
        location_code: int | None = None,
    ) -> list[SerpResult]: ...


def _to_optional_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return None


def _to_optional_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _parse_keyword_idea(raw_item: Mapping[str, Any]) -> KeywordIdea | None:
    raw_keyword = raw_item.get("keyword")
    if not isinstance(raw_keyword, str) or not raw_keyword.strip():
        return None

    keyword_info_raw = raw_item.get("keyword_info")
    keyword_info: Mapping[str, Any] = (
        keyword_info_raw if isinstance(keyword_info_raw, Mapping) else {}
    )

    keyword_props_raw = raw_item.get("keyword_properties")
    keyword_props: Mapping[str, Any] = (
        keyword_props_raw if isinstance(keyword_props_raw, Mapping) else {}
    )

    intent_info_raw = raw_item.get("search_intent_info")
    intent_info: Mapping[str, Any] = intent_info_raw if isinstance(intent_info_raw, Mapping) else {}

    search_volume = _to_optional_int(keyword_info.get("search_volume")) or 0
    cpc = _to_optional_float(keyword_info.get("cpc"))
    competition = _to_optional_float(keyword_info.get("competition"))
    keyword_difficulty = _to_optional_int(keyword_props.get("keyword_difficulty"))

    raw_intent = intent_info.get("main_intent")
    main_intent = raw_intent.strip() if isinstance(raw_intent, str) and raw_intent.strip() else None

    return KeywordIdea(
        keyword=raw_keyword.strip(),
        search_volume=search_volume,
        cpc=cpc,
        competition=competition,
        keyword_difficulty=keyword_difficulty,
        main_intent=main_intent,
    )


def _parse_serp_result(raw_item: Mapping[str, Any]) -> SerpResult | None:
    if raw_item.get("type") != "organic":
        return None

    rank_absolute = _to_optional_int(raw_item.get("rank_absolute"))
    if rank_absolute is None:
        return None

    domain = raw_item.get("domain")
    title = raw_item.get("title")
    url = raw_item.get("url")
    description = raw_item.get("description")

    return SerpResult(
        rank_absolute=rank_absolute,
        domain=domain if isinstance(domain, str) else "",
        title=title if isinstance(title, str) else "",
        url=url if isinstance(url, str) else "",
        description=description if isinstance(description, str) else "",
    )


class HttpDataForSEOClient:
    """HTTP client for DataForSEO v3 endpoints using Python stdlib urllib."""

    def __init__(
        self,
        *,
        login: str,
        password: str,
        timeout_seconds: float = 30.0,
        opener: Callable[[urllib.request.Request, float], Any] | None = None,
    ) -> None:
        cleaned_login = login.strip()
        cleaned_password = password.strip()
        if not cleaned_login or not cleaned_password:
            raise DataForSEOConfigError(
                "DATAFORSEO_LOGIN and DATAFORSEO_PASSWORD must be non-empty."
            )
        self._login = cleaned_login
        self._password = cleaned_password
        self._timeout_seconds = timeout_seconds
        self._opener = opener

    @classmethod
    def from_env(
        cls,
        *,
        timeout_seconds: float = 30.0,
        opener: Callable[[urllib.request.Request, float], Any] | None = None,
    ) -> HttpDataForSEOClient:
        login = os.environ.get("DATAFORSEO_LOGIN", "")
        password = os.environ.get("DATAFORSEO_PASSWORD", "")
        if not login.strip() or not password.strip():
            raise DataForSEOConfigError(
                "Missing DATAFORSEO_LOGIN or DATAFORSEO_PASSWORD environment variables."
            )
        return cls(
            login=login,
            password=password,
            timeout_seconds=timeout_seconds,
            opener=opener,
        )

    def _auth_header(self) -> str:
        token_bytes = f"{self._login}:{self._password}".encode()
        encoded = base64.b64encode(token_bytes).decode("ascii")
        return f"Basic {encoded}"

    def _post_task(self, url: str, payload: list[dict[str, Any]]) -> Mapping[str, Any]:
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            url=url,
            data=body,
            method="POST",
            headers={
                "Authorization": self._auth_header(),
                "Content-Type": "application/json",
            },
        )

        try:
            if self._opener is not None:
                response_ctx = self._opener(request, self._timeout_seconds)
            else:
                response_ctx = urllib.request.urlopen(request, timeout=self._timeout_seconds)
            with response_ctx as response:
                raw_text = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            error_body = exc.read().decode("utf-8", errors="replace")
            raise DataForSEOAPIError(exc.code, f"HTTP {exc.code}: {error_body}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise DataForSEOTransportError(f"DataForSEO network request failed: {exc}") from exc

        try:
            parsed: Any = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise DataForSEOTransportError(f"Invalid JSON from DataForSEO: {exc}") from exc

        if not isinstance(parsed, Mapping):
            raise DataForSEOTransportError("Unexpected non-object JSON from DataForSEO.")

        top_status = _to_optional_int(parsed.get("status_code"))
        if top_status is not None and top_status != 20000:
            top_message = str(parsed.get("status_message", "Unknown API error"))
            raise DataForSEOAPIError(top_status, top_message)

        tasks = parsed.get("tasks")
        if not isinstance(tasks, list) or not tasks or not isinstance(tasks[0], Mapping):
            raise DataForSEOTransportError("DataForSEO response missing tasks[0].")

        first_task: Mapping[str, Any] = tasks[0]
        task_status = _to_optional_int(first_task.get("status_code"))
        if task_status != 20000:
            task_message = str(first_task.get("status_message", "Unknown task error"))
            raise DataForSEOAPIError(task_status or -1, task_message)

        return first_task

    def fetch_keyword_ideas(
        self,
        keywords: Sequence[str],
        *,
        location_name: str,
        language_name: str = "English",
        limit: int = 50,
        location_code: int | None = None,
    ) -> list[KeywordIdea]:
        cleaned_keywords = [kw.strip() for kw in keywords if kw.strip()]
        if not cleaned_keywords:
            raise ValueError("keywords must contain at least one non-empty keyword.")

        task_payload: dict[str, Any] = {
            "keywords": cleaned_keywords,
            "language_name": language_name,
            "limit": limit,
            "order_by": ["keyword_info.search_volume,desc"],
        }
        if location_code is not None:
            task_payload["location_code"] = location_code
        else:
            task_payload["location_name"] = location_name

        task = self._post_task(KEYWORD_IDEAS_URL, [task_payload])
        raw_result = task.get("result")
        if raw_result is None:
            return []
        if not isinstance(raw_result, list):
            raise DataForSEOTransportError("Unexpected tasks[0].result format for keyword_ideas.")

        raw_items: list[Any] = raw_result
        if (
            len(raw_result) == 1
            and isinstance(raw_result[0], Mapping)
            and "items" in raw_result[0]
            and "keyword" not in raw_result[0]
        ):
            nested_items = raw_result[0].get("items")
            raw_items = nested_items if isinstance(nested_items, list) else []

        ideas: list[KeywordIdea] = []
        for entry in raw_items:
            if isinstance(entry, Mapping):
                parsed_idea = _parse_keyword_idea(entry)
                if parsed_idea is not None:
                    ideas.append(parsed_idea)
        return ideas

    def fetch_serp_results(
        self,
        keyword: str,
        *,
        location_name: str,
        language_code: str = "en",
        depth: int = 10,
        location_code: int | None = None,
    ) -> list[SerpResult]:
        cleaned_keyword = keyword.strip()
        if not cleaned_keyword:
            raise ValueError("keyword must be non-empty.")

        task_payload: dict[str, Any] = {
            "keyword": cleaned_keyword,
            "language_code": language_code,
            "device": "desktop",
            "depth": depth,
        }
        if location_code is not None:
            task_payload["location_code"] = location_code
        else:
            task_payload["location_name"] = location_name

        task = self._post_task(SERP_ORGANIC_URL, [task_payload])
        raw_result = task.get("result")
        if not isinstance(raw_result, list) or not raw_result:
            return []
        first_result = raw_result[0]
        if not isinstance(first_result, Mapping):
            return []

        raw_items = first_result.get("items")
        if not isinstance(raw_items, list):
            return []

        results: list[SerpResult] = []
        for entry in raw_items:
            if isinstance(entry, Mapping):
                parsed_serp = _parse_serp_result(entry)
                if parsed_serp is not None:
                    results.append(parsed_serp)
        return results


class ClinicSeedDataForSEOClient:
    """Free local fallback client deriving keyword ideas from clinic profile metadata."""

    def __init__(
        self,
        *,
        niche: str = "",
        city: str = "",
        services: Sequence[str] = (),
        common_patient_questions: Sequence[str] = (),
    ) -> None:
        self._niche = niche.strip()
        self._city = city.strip()
        self._services = [s.strip() for s in services if s.strip()]
        self._questions = [q.strip() for q in common_patient_questions if q.strip()]

    def fetch_keyword_ideas(
        self,
        keywords: Sequence[str],
        *,
        location_name: str,
        language_name: str = "English",
        limit: int = 50,
        location_code: int | None = None,
    ) -> list[KeywordIdea]:
        cleaned_keywords = [kw.strip() for kw in keywords if kw.strip()]
        if not cleaned_keywords and not self._services and not self._niche and not self._questions:
            raise ValueError("keywords must contain at least one non-empty keyword.")

        city = self._city or location_name.strip()
        candidates: list[tuple[str, str]] = []
        seen: set[str] = set()

        def _add(term: str, intent: str) -> None:
            cleaned = " ".join(term.strip().split())
            key = cleaned.lower()
            if cleaned and key not in seen:
                seen.add(key)
                candidates.append((cleaned, intent))

        for question in self._questions:
            _add(question.rstrip("?"), "informational")

        for service in self._services:
            _add(service, "commercial")
            if city:
                _add(f"{service} in {city}", "local")
            _add(f"{service} benefits and recovery", "informational")

        if self._niche:
            _add(self._niche, "informational")
            if city:
                _add(f"{self._niche} clinic in {city}", "local")

        for kw in cleaned_keywords:
            _add(kw, "informational")

        ideas: list[KeywordIdea] = []
        for idx, (term, intent) in enumerate(candidates[:limit]):
            volume = max(100, 1000 - idx * 40)
            ideas.append(
                KeywordIdea(
                    keyword=term,
                    search_volume=volume,
                    cpc=None,
                    competition=None,
                    keyword_difficulty=None,
                    main_intent=intent,
                )
            )
        return ideas

    def fetch_serp_results(
        self,
        keyword: str,
        *,
        location_name: str,
        language_code: str = "en",
        depth: int = 10,
        location_code: int | None = None,
    ) -> list[SerpResult]:
        if not keyword.strip():
            raise ValueError("keyword must be non-empty.")
        return []


def build_dataforseo_client(
    *,
    niche: str = "",
    city: str = "",
    services: Sequence[str] = (),
    common_patient_questions: Sequence[str] = (),
) -> DataForSEOClient:
    """Return HttpDataForSEOClient when credentials are set, else free clinic-seed fallback."""
    login = os.environ.get("DATAFORSEO_LOGIN", "").strip()
    password = os.environ.get("DATAFORSEO_PASSWORD", "").strip()
    if login and password:
        return HttpDataForSEOClient(login=login, password=password)
    return ClinicSeedDataForSEOClient(
        niche=niche,
        city=city,
        services=services,
        common_patient_questions=common_patient_questions,
    )


class FakeDataForSEOClient:
    """Deterministic offline DataForSEO client for tests."""

    def __init__(
        self,
        *,
        keyword_ideas: Sequence[KeywordIdea] | None = None,
        serp_results: Mapping[str, Sequence[SerpResult]] | None = None,
    ) -> None:
        self._keyword_ideas: list[KeywordIdea] | None = (
            list(keyword_ideas) if keyword_ideas is not None else None
        )
        self._serp_results: dict[str, list[SerpResult]] = (
            {k.strip().lower(): list(v) for k, v in serp_results.items()}
            if serp_results is not None
            else {}
        )
        self.keyword_idea_calls: list[dict[str, Any]] = []
        self.serp_calls: list[dict[str, Any]] = []

    def fetch_keyword_ideas(
        self,
        keywords: Sequence[str],
        *,
        location_name: str,
        language_name: str = "English",
        limit: int = 50,
        location_code: int | None = None,
    ) -> list[KeywordIdea]:
        cleaned_keywords = [kw.strip() for kw in keywords if kw.strip()]
        if not cleaned_keywords:
            raise ValueError("keywords must contain at least one non-empty keyword.")

        self.keyword_idea_calls.append(
            {
                "keywords": cleaned_keywords,
                "location_name": location_name,
                "language_name": language_name,
                "limit": limit,
                "location_code": location_code,
            }
        )

        if self._keyword_ideas is not None:
            sorted_ideas = sorted(
                self._keyword_ideas,
                key=lambda item: (-item.search_volume, item.keyword.lower()),
            )
            return sorted_ideas[:limit]

        synthesized: list[KeywordIdea] = []
        for idx, kw in enumerate(cleaned_keywords):
            volume = max(100, 1200 - idx * 80)
            synthesized.append(
                KeywordIdea(
                    keyword=kw.lower(),
                    search_volume=volume,
                    cpc=2.50,
                    competition=0.45,
                    keyword_difficulty=32,
                    main_intent="informational",
                )
            )
        return synthesized[:limit]

    def fetch_serp_results(
        self,
        keyword: str,
        *,
        location_name: str,
        language_code: str = "en",
        depth: int = 10,
        location_code: int | None = None,
    ) -> list[SerpResult]:
        cleaned_keyword = keyword.strip()
        if not cleaned_keyword:
            raise ValueError("keyword must be non-empty.")

        self.serp_calls.append(
            {
                "keyword": cleaned_keyword,
                "location_name": location_name,
                "language_code": language_code,
                "depth": depth,
                "location_code": location_code,
            }
        )

        configured = self._serp_results.get(cleaned_keyword.lower())
        if configured is not None:
            return configured[:depth]

        slug = "-".join(cleaned_keyword.lower().split())
        defaults = [
            SerpResult(
                rank_absolute=1,
                domain="healthline.com",
                title=f"{cleaned_keyword.title()}: Overview and Patient Guide",
                url=f"https://www.healthline.com/health/{slug}",
                description=f"Clinical guide covering {cleaned_keyword}.",
            ),
            SerpResult(
                rank_absolute=2,
                domain="mayoclinic.org",
                title=f"{cleaned_keyword.title()} - Symptoms, Care & Options",
                url=f"https://www.mayoclinic.org/tests-procedures/{slug}",
                description=f"Evidence-based overview for patients in {location_name}.",
            ),
        ]
        return defaults[:depth]
