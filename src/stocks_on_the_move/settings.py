"""Runtime configuration as one validated object (ADR-007).

Every knob the strategy reads from the environment is a field here, under the
same variable name and with the same default it had as a module constant in
``momentum.py``. ``Settings.from_env()`` reads the process environment once,
at the start of ``main()``; nothing is read at import time, and uv's
``--env-file`` is the only ``.env`` loader.

``uv run python -m stocks_on_the_move.settings --example`` renders
``.env.example`` from the model; a test keeps the committed file equal to
that output. ``--check`` loads the environment and prints the result with
secrets masked, which is the quickest way to see why a run refuses to start.
"""

from __future__ import annotations

import argparse
import ipaddress
import sys
import textwrap
from collections.abc import Sequence
from ipaddress import IPv4Address, IPv6Address
from pathlib import Path
from typing import Any, Literal

import annotated_types
from pydantic import Field, SecretStr, ValidationError, ValidationInfo, field_validator
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from stocks_on_the_move.funds import FUNDS


class SettingsError(ValueError):
    """The environment holds a value the model rejects. The message names every offending variable."""


_DEFAULT_RUNS_DIR = Path("runs")

# what the settings and the strategy's parameters both say of such a hold rank (ADR-044)
HOLD_RANK_TOO_LOW = (
    "a hold rank below UNIVERSE_MOST_TRADED would sell names the run may buy; "
    "give that count or more, or 0 for one and a half times it"
)

# and of the two ends of the ranking a holding is judged by (ADR-045)
HOLD_CUT_OFF_TOO_LOW = (
    "HOLD_CUT_OFF_PCT below CUT_OFF_PCT would sell what the run may buy; "
    "give CUT_OFF_PCT or more, or 0 for the same as CUT_OFF_PCT"
)

# and of the limits on a holding after it is bought (ADR-043)
TRIM_TOO_LOW = (
    "TRIM_ABOVE_WEIGHT at or under MAX_WEIGHT would sell what the run may buy; "
    "give a fraction above MAX_WEIGHT, 1 to never trim, or 0 for no trim, which needs RESIZE_AFTER_DAYS above 0"
)
NOTHING_LIMITS_A_HOLDING = (
    "RESIZE_AFTER_DAYS=0 with TRIM_ABOVE_WEIGHT=0 leaves nothing that limits a holding after it is bought; "
    "set TRIM_ABOVE_WEIGHT above MAX_WEIGHT, or to 1 to say that no limit is wanted"
)

# and of idle cash held in a fund where nothing says that the units are the strategy's (ADR-056)
PARKING_NEEDS_THE_COMPARISON = (
    "RECONCILE=off compares nothing, and no unit of a fund is bought or sold without the comparison; "
    "give RECONCILE=block_buys or warn, or PARK_CASH_IN=none"
)


def _state_file(name: str, description: str) -> Any:
    """A state file at the root of RUNS_DIR unless set explicitly (ADR-029); the example shows the default path."""
    return Field(
        default_factory=lambda data: str(data["runs_dir"] / name),
        description=f"{description} Lives at the root of RUNS_DIR unless set.",
        json_schema_extra={"example_default": str(_DEFAULT_RUNS_DIR / name)},
    )


class Settings(BaseSettings):
    """All configuration, validated once. Field names are the environment variable names in lower case."""

    model_config = SettingsConfigDict(env_file=None, frozen=True, validate_default=True)

    # ── Kite credentials ─────────────────────────────────────────────────
    kite_api_key: SecretStr = Field(min_length=1, description="Kite Connect API key from the developer console.")
    kite_api_secret: SecretStr = Field(
        min_length=1, description="Kite Connect API secret. Rotate it if it ever lands in a chat or a log."
    )

    # ── Kite session (ADR-005) ───────────────────────────────────────────
    kite_session_file: Path = Field(
        Path("~/.config/stocks-on-the-move/kite_session.json"),
        description="Where the day's access token is cached, mode 0600. A leading ~ expands.",
    )
    kite_redirect_port: int = Field(
        8765,
        ge=0,
        le=65535,
        description=(
            "Loopback port that captures the login redirect. The app's redirect URL in the Kite console "
            "must be http://127.0.0.1:<port>/. 0 disables the listener; the token is pasted instead."
        ),
    )
    kite_open_browser: bool = Field(True, description="Open the login URL in the default browser.")
    kite_forget_session: bool = Field(False, description="Discard the cached session and log in afresh.")

    # ── Safety switches ──────────────────────────────────────────────────
    allow_kite_execution: bool = Field(
        True, description="0 = paper mode: run the whole pipeline and write the ledgers, but send no orders."
    )
    kill_switch: bool = Field(
        False,
        description=(
            "1 = ignore the weekday guard and try to sell every holding of the strategy's, then exit. One that may be "
            "the owner's is left (ADR-053): look at what remains."
        ),
    )
    force_resize: bool = Field(
        False, description="1 = rebalance position sizes on this run, whatever RESIZE_AFTER_DAYS says."
    )
    plan_only: bool = Field(
        False,
        description=(
            "1 = decide everything, send nothing, write no state: the plan goes to the run directory and the "
            "console (ADR-022). Wins over ALLOW_KITE_EXECUTION and skips the weekday guard."
        ),
    )
    kite_registered_ips: str = Field(
        "",
        description=(
            "The addresses registered with Zerodha for API orders: at most two, IPv4 or IPv6, separated by a comma "
            "(ADR-035). A run that would send orders does not start when its Kite requests leave from any other "
            "address; paper and plan runs only report it. Empty turns the check off."
        ),
    )
    reconcile: Literal["block_buys", "warn", "off"] = Field(
        "block_buys",
        description=(
            "'warn' = a live run, and a plan of one, reads the account's holdings and funds from Kite, compares them "
            "with the ledger and reports what differs; it holds back no trade (ADR-042). 'block_buys' = the same, "
            "and a run that finds a difference, or cannot look, sends no buy and no top-up; it holds back no sale. "
            "Under both, a holding the instrument list no longer names is carried under its new series where the "
            "broker's row bears it out, and traded under that symbol. 'off' = nothing is compared and nothing is "
            "followed; where there is a record of outside holdings the holdings are read all the same, to know whose "
            "a stock is, which is asked of every order whatever this is (ADR-053). A paper run never compares. In a "
            "live run an order whose row cannot be written to orders.csv is not sent, whatever this is."
        ),
    )
    reconcile_cash_tolerance: float = Field(
        100.0,
        ge=0,
        allow_inf_nan=False,  # an infinite tolerance would let any shortfall through
        description=(
            "Rupees by which the broker's cash may differ from the ledger's before the comparison says so "
            "(ADR-042). Under RECONCILE=block_buys a shortfall beyond it holds back the run's buys."
        ),
    )

    # ── Universe and regime ──────────────────────────────────────────────
    index_symbol: str = Field(
        "NIFTY 50", description="Index whose 200-day moving average sets the bull or bear regime."
    )
    index_exchange: str = Field("NSE", description="Exchange segment of that index.")
    use_full_nifty_universe: bool = Field(
        False, description="1 = rank every NSE equity instead of the NIFTY 500 constituents."
    )
    universe_most_traded: int = Field(
        500,
        ge=0,
        description=(
            "Rank, and open positions in, only this many names of the list above: the ones with the highest median "
            "rupee turnover over their last 126 candles (ADR-052). 500 with USE_FULL_NIFTY_UNIVERSE=1 is the most "
            "traded 500 of the exchange. 0 = the whole list, and then no entry filter looks at how much a name trades."
        ),
    )
    universe_hold_rank: int = Field(
        0,
        ge=0,
        description=(
            "With UNIVERSE_MOST_TRADED set, keep a holding that has left those names while its place by turnover is "
            "this or better, judged by the usual exits and never increased (ADR-044). 0 = one and a half times the "
            "count, rounded down. A value below the count is refused."
        ),
    )
    universe_min_price: float = Field(
        10,
        ge=0,
        allow_inf_nan=False,
        description=(
            "With UNIVERSE_MOST_TRADED set, open no position in a name whose last close is under this many rupees "
            "(ADR-044). It is no reason to sell a holding. 0 = no floor."
        ),
    )

    # ── Sizing and risk ──────────────────────────────────────────────────
    account_value: float = Field(0, ge=0, description="Legacy account size. Only the default for STARTING_CASH.")
    starting_cash: float = Field(
        default_factory=lambda data: data["account_value"],
        ge=0,
        description="Cash before any ledger row. Changing it changes the meaning of every historical row.",
        json_schema_extra={"example_default": "<same as ACCOUNT_VALUE>"},
    )
    risk_factor: float = Field(
        0.002,
        ge=0,
        description=(
            "Fraction of equity risked per ATR when sizing a position. In the replays of ADR-055 0.002 kept about "
            "four fifths of the account invested and 0.001 about half, with smaller falls."
        ),
    )
    atr_period: int = Field(20, gt=0, description="Days in the ATR used for sizing and the trailing stop.")
    max_weight: float = Field(0.10, gt=0, le=1, description="Cap on one position as a fraction of equity.")
    resize_after_days: int = Field(
        0,
        ge=0,
        description=(
            "Rebalance position sizes when the last rebalance is at least this many days old, or none is on record "
            "(ADR-043). 0 = never (ADR-055), unless FORCE_RESIZE is set; TRIM_ABOVE_WEIGHT must then say what limits "
            "a holding."
        ),
    )
    trim_above_weight: float = Field(
        0.15,
        ge=0,
        le=1,
        allow_inf_nan=False,
        description=(
            "On every run, sell a holding worth more than this fraction of equity down to MAX_WEIGHT of it, after the "
            "size rebalance and before the new buys (ADR-043). Must be above MAX_WEIGHT. 0 = no trim, which "
            "RESIZE_AFTER_DAYS=0 does not accept; 1 = no trim and no other limit wanted."
        ),
    )
    max_positions: int = Field(25, gt=0, description="Stop opening new positions at this count.")
    min_position_fraction: float = Field(
        0.5,
        ge=0,
        le=1,
        description=(
            "Open a new position only when the cash covers at least this fraction of its target size (ADR-026). "
            "1 = full positions only, the book's rule; 0 = buy whatever the cash covers."
        ),
    )
    cut_off_pct: float = Field(
        0.20,
        gt=0,
        le=1,
        description=(
            "Buy only names ranked in this top fraction of the ranking. Since ADR-033 the ranking is every "
            "scoreable name in the universe, not only those that pass the entry filters, so this fraction covers "
            "more names than it did. What is held is judged by HOLD_CUT_OFF_PCT (ADR-045)."
        ),
    )
    hold_cut_off_pct: float = Field(
        0.35,
        ge=0,
        le=1,
        description=(
            "Sell a holding once it ranks outside this top fraction of the ranking (ADR-045). At least CUT_OFF_PCT: "
            "a holding between the two is kept and not added to. 0 = the same as CUT_OFF_PCT; 1 = never sell on rank."
        ),
    )
    exit_multiple: float = Field(
        5.0, gt=0, description="Trailing stop: sell when the close is this many ATRs below the 40-day high close."
    )
    max_atr_pct: float = Field(0.10, gt=0, description="Skip names whose ATR exceeds this fraction of their price.")
    max_gap_pct: float = Field(
        0.15,
        ge=0,
        le=1,
        description=(
            "Skip, and exit, names whose largest one-day close-to-close move in the last 90 trading days is at "
            "least this fraction (ADR-025). 1 disables the rule."
        ),
    )
    min_price_band_pct: float = Field(
        5.0,
        ge=0,
        description=(
            "Open a new position only in a name whose daily price band is at least this percent (ADR-034). A 2% "
            "band marks ESM Stage II, which trades only in periodic call auctions: 5 excludes that and nothing else, "
            "10 also excludes every 5% surveillance band. 'No Band' (the F&O names) always passes; 0 disables."
        ),
    )

    # ── Scheduling ───────────────────────────────────────────────────────
    trading_weekday: int = Field(
        2, ge=0, le=6, description="Weekday (IST) the run is allowed on: 0 = Monday ... 6 = Sunday."
    )

    # ── Cash flow for this run ───────────────────────────────────────────
    env_cashflow: float = Field(
        0.0,
        description=(
            "Deposit (+) or withdrawal (-) appended to the cash ledger when the run starts. "
            "Set it for exactly one run; never leave it in .env."
        ),
    )
    cashflow_note: str = Field("env-cashflow", description="Note column of that ledger row.")

    # ── Idle cash (ADR-056) ──────────────────────────────────────────────
    park_cash_in: str = Field(
        "none",
        description=(
            "Where cash that a run leaves is held. 'none' = as cash; units of a fund that the portfolio has already "
            f"stay, and go for purchases and withdrawals until they are used up. {', '.join(FUNDS)} = in units of "
            "that liquid ETF, sold again for what a purchase or a withdrawal is short of. The fund must be the "
            "strategy's alone: one the account holds beside it is not bought. 'sell' = the run sells the units "
            "there are and buys none."
        ),
    )
    park_min_value: float = Field(
        10_000,
        ge=0,
        allow_inf_nan=False,
        description="The least worth of units a run buys, in rupees: below it the cash stays cash.",
    )

    # ── Friction ─────────────────────────────────────────────────────────
    charge_model: Literal["schedule", "flat"] = Field(
        "schedule",
        description=(
            "What a trade is charged: 'schedule' books the broker's charges for an NSE delivery trade, "
            "the DP charge on a day's sales of one stock included; 'flat' books FEES_PCT on every trade (ADR-040)."
        ),
    )
    fees_pct: float = Field(
        0.0015, ge=0, description="All-in fee fraction booked on every trade. Read only under CHARGE_MODEL=flat."
    )
    slippage_pct: float = Field(0.0005, ge=0, description="Slippage fraction booked on every trade.")

    # ── Order confirmation (ADR-019) ─────────────────────────────────────
    fill_timeout_seconds: int = Field(
        120, ge=1, le=900, description="Seconds to wait for an order to fill before cancelling what has not."
    )
    fill_poll_seconds: float = Field(2.0, ge=0.5, le=30, description="Seconds between two order-status polls.")
    max_entry_slippage_pct: float = Field(
        0.03,
        ge=0,
        description=(
            "Do not send a limit BUY whose best ask is more than this fraction above the last price (ADR-034). "
            "Applies to the series without market orders, where the top of a thin book can sit at the circuit; a "
            "SELL is never held back. 0 buys only at or below the last price."
        ),
    )

    # ── Kite rate limiting ───────────────────────────────────────────────
    kite_rps: float = Field(
        2.0,
        ge=0,
        description=(
            "Ceiling on Kite calls per second, candle downloads apart: orders, order status, quotes and the rest "
            "(floored at 0.1)."
        ),
    )
    kite_historical_rps: float = Field(
        2.75,
        gt=0,
        le=3,
        description=(
            "Candle downloads per second, paced on their own (ADR-036). Kite allows 3; lower it if run.json "
            "shows rate-limited candle requests."
        ),
    )
    kite_quote_rps: float = Field(
        1.0,
        gt=0,
        le=2,
        description=(
            "Quote and last-price calls per second, on top of KITE_RPS (ADR-036). Kite documents 1; 2 is the "
            "pace runs kept before ADR-036."
        ),
    )
    kite_max_retries: int = Field(6, ge=1, description="Attempts per Kite call while it answers 'too many requests'.")

    # ── Candle cache ─────────────────────────────────────────────────────
    refresh_candles: bool = Field(
        False,
        description=(
            "1 = check every candle file against Kite again, though it was already checked today (ADR-037). "
            "A run reads only candles dated before its own date, and asks Kite about each name once a day; "
            "while this is set, every run downloads everything again."
        ),
    )

    # ── Logging (ADR-015) ────────────────────────────────────────────────
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        "INFO",
        description="Console log level. The run's log file under RUNS_DIR always gets DEBUG.",
    )

    # ── Files ────────────────────────────────────────────────────────────
    # runs_dir comes first: the six state files derive their default from its validated value (ADR-029).
    runs_dir: Path = Field(
        _DEFAULT_RUNS_DIR,
        description=(
            "The account's directory, git-ignored (ADR-029): the six state files at its root and one "
            "<date>/<time>-<mode>/ directory per run with the ranking, exits, sizes, trades and log (ADR-006)."
        ),
    )
    portfolio_file: str = _state_file("current_portfolio.csv", "Positions going into the run: SYMBOL,QUANTITY.")
    out_file: str = _state_file("next_portfolio.csv", "Positions after the run.")
    cash_ledger_file: str = _state_file("cash_ledger.csv", "Deposits and withdrawals: date, amount, note.")
    trades_ledger_file: str = _state_file("trades_ledger.csv", "Every placed or paper trade and its cash effect.")
    state_file: str = _state_file(
        "strategy_state.json", "The run's own state (ADR-043): the date of the last size rebalance."
    )
    outside_holdings_file: str = _state_file(
        "outside_holdings.json",
        "The shares in the account that are not the strategy's, as confirmed with stocks-on-the-move-outside "
        "(ADR-053). Never edited by hand.",
    )
    cache_dir: Path = Field(Path(".cache_candles"), description="Per-instrument daily-candle cache; regenerable.")
    nse_files_dir: Path = Field(
        Path(".cache_nse"),
        description=(
            "NSE's daily price files and PR bundles, and the backtest store built from them (ADR-039): "
            "about 2 GB, ignored by git, regenerable. No run reads it."
        ),
    )

    @field_validator("*", mode="before")
    @classmethod
    def _strip_strings(cls, value: Any) -> Any:
        """A stray space in the environment must not turn a value into junk or, worse, into 'true'."""
        return value.strip() if isinstance(value, str) else value

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_level(cls, value: Any) -> Any:
        return value.upper() if isinstance(value, str) else value

    @field_validator("kite_session_file", "cache_dir", "nse_files_dir", "runs_dir")
    @classmethod
    def _expand_user(cls, value: Path) -> Path:
        return value.expanduser()

    @field_validator("universe_hold_rank")
    @classmethod
    def _hold_rank_covers_the_count(cls, value: int, info: ValidationInfo) -> int:
        """Not between nothing and the count; a count that is itself refused has its own message (ADR-044)."""
        if 0 < value < info.data.get("universe_most_traded", 0):
            raise ValueError(HOLD_RANK_TOO_LOW)
        return value

    @field_validator("hold_cut_off_pct")
    @classmethod
    def _hold_what_may_be_bought(cls, value: float, info: ValidationInfo) -> float:
        """Not between nothing and the entry cut-off; one that is itself refused has its own message (ADR-045)."""
        if 0 < value < info.data.get("cut_off_pct", 0):
            raise ValueError(HOLD_CUT_OFF_TOO_LOW)
        return value

    @field_validator("trim_above_weight")
    @classmethod
    def _something_limits_a_holding(cls, value: float, info: ValidationInfo) -> float:
        """Above the weight a buy is capped at, and not off with the rebalance off as well (ADR-043).

        A weight or an interval that is itself refused is not in ``info.data`` and has its own message.
        """
        if 0 < value < 1 and value <= info.data.get("max_weight", 0):
            raise ValueError(TRIM_TOO_LOW)
        if value == 0 and info.data.get("resize_after_days") == 0:
            raise ValueError(NOTHING_LIMITS_A_HOLDING)
        return value

    @field_validator("park_cash_in")
    @classmethod
    def _a_fund_or_a_word(cls, value: str, info: ValidationInfo) -> str:
        """``none``, ``sell`` or a fund of the table, and the last two only where the ledger is compared (ADR-056).

        A ``RECONCILE`` that is itself refused is not in ``info.data`` and has its own message.
        """
        if value.lower() in ("none", "sell"):
            value = value.lower()
        elif value.upper() in FUNDS:
            value = value.upper()
        else:
            raise ValueError(f"give 'none', 'sell' or one of {', '.join(FUNDS)}")
        if value != "none" and info.data.get("reconcile") == "off":
            raise ValueError(PARKING_NEEDS_THE_COMPARISON)
        return value

    @field_validator("kite_registered_ips")
    @classmethod
    def _canonical_addresses(cls, value: str) -> str:
        """Each entry an address, at most two, kept in its canonical spelling. The message never repeats the value."""
        parts = [part.strip() for part in value.split(",") if part.strip()]
        if len(parts) > 2:
            raise ValueError("at most two addresses: Zerodha registers a primary and a secondary")
        try:
            return ",".join(str(ipaddress.ip_address(part)) for part in parts)
        except ValueError:
            raise ValueError("each entry must be an IPv4 or IPv6 address, separated by a comma") from None

    @property
    def kite_min_interval(self) -> float:
        """Seconds between Kite calls implied by KITE_RPS."""
        return 1.0 / max(self.kite_rps, 0.1)

    @property
    def kite_historical_interval(self) -> float:
        """Seconds between candle downloads implied by KITE_HISTORICAL_RPS (ADR-036)."""
        return 1.0 / self.kite_historical_rps

    @property
    def kite_quote_interval(self) -> float:
        """Seconds between quote or last-price calls implied by KITE_QUOTE_RPS (ADR-036)."""
        return 1.0 / self.kite_quote_rps

    @property
    def registered_addresses(self) -> tuple[IPv4Address | IPv6Address, ...]:
        """KITE_REGISTERED_IPS as addresses; empty when the check is off (ADR-035)."""
        return tuple(ipaddress.ip_address(part) for part in self.kite_registered_ips.split(",") if part)

    @classmethod
    def from_env(cls) -> Settings:
        """Read the process environment; raise SettingsError naming every bad variable."""
        try:
            return cls()
        except ValidationError as exc:
            raise SettingsError(describe_errors(exc)) from None

    @classmethod
    def from_values(cls, **values: Any) -> Settings:
        """Build from explicit values only, ignoring the environment. For tests and tools."""
        return _ExplicitSettings(**values)


class _ExplicitSettings(Settings):
    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings,)


def describe_errors(exc: ValidationError) -> str:
    """One line per problem, ENV_NAME first. Values are left out: one of them may be a secret."""
    lines = ["Configuration error in the environment:"]
    for err in exc.errors():
        if err["type"] == "default_factory_not_called":
            continue  # a derived default (STARTING_CASH, a state file) failed with its source; that error is listed
        loc = err["loc"]
        name = str(loc[0]).upper() if loc else "<settings>"
        lines.append(f"  {name}: {err['msg']}")
    return "\n".join(lines)


# ═════════════════════════════════════════════════════════════════════════
# .env.example generator
# ═════════════════════════════════════════════════════════════════════════
# Field names per section, in the order the example prints them. A test checks
# that every field of Settings appears here exactly once.
EXAMPLE_SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Kite credentials (required)", ("kite_api_key", "kite_api_secret")),
    (
        "Kite session (ADR-005)",
        ("kite_session_file", "kite_redirect_port", "kite_open_browser", "kite_forget_session"),
    ),
    (
        "Safety switches",
        (
            "allow_kite_execution",
            "kill_switch",
            "force_resize",
            "plan_only",
            "kite_registered_ips",
            "reconcile",
            "reconcile_cash_tolerance",
        ),
    ),
    (
        "Universe and regime",
        (
            "index_symbol",
            "index_exchange",
            "use_full_nifty_universe",
            "universe_most_traded",
            "universe_hold_rank",
            "universe_min_price",
        ),
    ),
    (
        "Sizing and risk",
        (
            "account_value",
            "starting_cash",
            "risk_factor",
            "atr_period",
            "max_weight",
            "resize_after_days",
            "trim_above_weight",
            "max_positions",
            "min_position_fraction",
            "cut_off_pct",
            "hold_cut_off_pct",
            "exit_multiple",
            "max_atr_pct",
            "max_gap_pct",
            "min_price_band_pct",
        ),
    ),
    ("Scheduling", ("trading_weekday",)),
    ("Cash flow for this run", ("env_cashflow", "cashflow_note")),
    ("Idle cash (ADR-056)", ("park_cash_in", "park_min_value")),
    ("Friction", ("charge_model", "fees_pct", "slippage_pct")),
    (
        "Order placement and confirmation (ADR-019, ADR-034)",
        ("fill_timeout_seconds", "fill_poll_seconds", "max_entry_slippage_pct"),
    ),
    ("Kite rate limiting (ADR-036)", ("kite_rps", "kite_historical_rps", "kite_quote_rps", "kite_max_retries")),
    ("Candle cache (ADR-037)", ("refresh_candles",)),
    ("Logging", ("log_level",)),
    (
        "Files",
        (
            "runs_dir",
            "portfolio_file",
            "out_file",
            "cash_ledger_file",
            "trades_ledger_file",
            "state_file",
            "outside_holdings_file",
            "cache_dir",
            "nse_files_dir",
        ),
    ),
)

EXAMPLE_HEADER = """\
# Generated from src/stocks_on_the_move/settings.py by
#   uv run python -m stocks_on_the_move.settings --example > .env.example
# Edit the model, not this file; a test keeps the two identical.
#
# Copy to .env, fill in the two credentials, then run:
#   uv run --env-file .env stocks-on-the-move
# Commented lines show the default; uncomment to override.
# Booleans accept 1/0, true/false, yes/no, on/off. Anything else refuses to start.
"""


def _format_default(info: FieldInfo) -> str:
    extra = info.json_schema_extra if isinstance(info.json_schema_extra, dict) else {}
    if "example_default" in extra:
        return str(extra["example_default"])
    value = info.default
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _format_range(info: FieldInfo) -> str:
    parts = []
    for meta in info.metadata:
        if isinstance(meta, annotated_types.Ge):
            parts.append(f"at least {meta.ge}")
        elif isinstance(meta, annotated_types.Gt):
            parts.append(f"more than {meta.gt}")
        elif isinstance(meta, annotated_types.Le):
            parts.append(f"at most {meta.le}")
        elif isinstance(meta, annotated_types.Lt):
            parts.append(f"less than {meta.lt}")
    return ", ".join(parts)


def render_example() -> str:
    """The text of .env.example: every field, its description, its range and its default."""
    out = [EXAMPLE_HEADER]
    for title, names in EXAMPLE_SECTIONS:
        out.append(f"# ── {title} ──")
        for name in names:
            info = Settings.model_fields[name]
            out.extend(f"# {line}" for line in textwrap.wrap(info.description or "", width=96))
            if bounds := _format_range(info):
                out.append(f"# Range: {bounds}.")
            env = name.upper()
            out.append(f"{env}=" if info.is_required() else f"# {env}={_format_default(info)}")
        out.append("")
    return "\n".join(out)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m stocks_on_the_move.settings", description=__doc__.split("\n\n")[0])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--example", action="store_true", help="print the text of .env.example")
    action.add_argument("--check", action="store_true", help="load settings from the environment and show them")
    args = parser.parse_args(argv)
    if args.example:
        sys.stdout.write(render_example())
        return 0
    try:
        settings = Settings.from_env()
    except SettingsError as exc:
        print(exc, file=sys.stderr)
        return 2
    for name, value in settings.model_dump().items():
        print(f"{name.upper()}={value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
