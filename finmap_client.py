import time
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import httpx

_KYIV = ZoneInfo("Europe/Kyiv")


class FinMapAPIError(Exception):
    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        self.message = message
        super().__init__(f"FinMap API {status_code}: {message}")


class AuthenticationError(FinMapAPIError):
    pass


@dataclass
class Account:
    id: str
    label: str
    currency_id: str
    balance: float


@dataclass
class Operation:
    id: str
    date: datetime
    sum: float
    type: str
    account_id: str
    category_name: str | None


def _to_ms(dt: datetime) -> int:
    # treat naive datetime as Kyiv time
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_KYIV)
    return int(dt.timestamp() * 1000)


def _from_ms(ms: int) -> datetime:
    # FinMap stores UTC ms; convert to Kyiv naive datetime
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).astimezone(_KYIV).replace(tzinfo=None)


class FinMapClient:
    MAX_PAGES = 50
    MAX_RETRIES = 3
    RETRY_BACKOFF_SECONDS = 1.0

    def __init__(self, api_key: str, base_url: str = "https://api.finmap.online"):
        self._client = httpx.Client(
            base_url=base_url,
            headers={"apiKey": api_key},
            timeout=30.0,
        )

    def get_accounts(self) -> list[Account]:
        data = self._request("GET", "/v2.2/accounts", params={"withBalances": "true"})
        accounts = data if isinstance(data, list) else data.get("list", [])
        return [
            Account(
                id=a["id"],
                label=a.get("label", a.get("name", a["id"])),
                currency_id=a.get("currencyId", "UAH"),
                balance=float(a.get("balance", 0) or 0),
            )
            for a in accounts
        ]

    def get_income_operations(
        self,
        account_ids: list[str],
        date_from: datetime,
        date_to: datetime,
        limit: int = 100,
    ) -> list[Operation]:
        all_ops: list[Operation] = []
        offset = 0

        for _ in range(self.MAX_PAGES):
            body = {
                "types": ["income"],
                "accountIds": account_ids,
                "startDate": _to_ms(date_from),
                "endDate": _to_ms(date_to),
                "limit": limit,
                "offset": offset,
            }
            data = self._request("POST", "/v2.2/operations/list", json=body)
            items = data.get("list", data) if isinstance(data, dict) else data

            for item in items:
                all_ops.append(
                    Operation(
                        id=item.get("id", ""),
                        date=_from_ms(item["date"]),
                        sum=float(item.get("sum", 0) or 0),
                        type=item.get("type", "income"),
                        account_id=item.get("accountToId", ""),
                        category_name=item.get("categoryName"),
                    )
                )

            if len(items) < limit:
                break
            offset += limit

        return all_ops

    def _request(self, method: str, path: str, **kwargs) -> dict | list:
        last_error: FinMapAPIError | None = None

        for attempt in range(self.MAX_RETRIES):
            try:
                response = self._client.request(method, path, **kwargs)
            except httpx.RequestError as e:
                last_error = FinMapAPIError(0, f"Network error: {e}")
            else:
                if response.status_code == 401:
                    raise AuthenticationError(401, "Invalid API key. Check FINMAP_API_KEY in .env")
                if response.is_success:
                    return response.json()

                content_type = response.headers.get("content-type", "")
                if "html" in content_type.lower():
                    message = "FinMap server is temporarily unavailable, please try again later"
                else:
                    message = response.text[:200]
                last_error = FinMapAPIError(response.status_code, message)

                if response.status_code < 500:
                    raise last_error  # client-side error — retrying won't help

            if attempt < self.MAX_RETRIES - 1:
                time.sleep(self.RETRY_BACKOFF_SECONDS * (attempt + 1))

        raise last_error

    def close(self):
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
