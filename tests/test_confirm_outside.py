"""Tests for ``stocks-on-the-move-outside``, the one writer of the record (ADR-053, points 10 to 14).

Against ``FakeBroker`` and a terminal that answers from a script. Every name,
ISIN and quantity is made up; 4,321 is a quantity of the owner's, which the
command never prints.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import sys
import threading
from datetime import date, timedelta
from pathlib import Path

import pytest
from kiteconnect.exceptions import PermissionException

from fakes import EVEN_WEEK_WEDNESDAY, FakeBroker
from stocks_on_the_move import confirm_outside as cmd
from stocks_on_the_move import files
from stocks_on_the_move.artifacts import RunArtifacts
from stocks_on_the_move.broker import BrokerError
from stocks_on_the_move.execution import ORDER_COLUMNS
from stocks_on_the_move.ledger import OUTSIDE_MARK, TRADE_COLUMNS, read_state, save_state, write_portfolio
from stocks_on_the_move.outside import (
    Entry,
    OutsideRecord,
    OutsideRecordError,
    beside_the_command,
    read_record,
    write_record,
)
from stocks_on_the_move.outside import needed as record_of
from stocks_on_the_move.ownership import Ownership
from stocks_on_the_move.pipeline import run
from stocks_on_the_move.universe import Listing, StaticUniverse
from test_outside_run import LISTINGS, MEMBERS, OWN, UNHINDERED, N, account, decisions, on_record, ready, sent, tells
from test_reconcile import DRIFTS, LOG, A, C, bull_market, entry, held

TODAY = EVEN_WEEK_WEDNESDAY.date()
YESTERDAY = TODAY - timedelta(days=1)
OWNED, OTHER = held("OWNED", 4_321, isin=OWN), held("540000", 4_321, isin=N, exchange="BSE")


class Terminal:
    """What the command printed and asked, and the owner's answers, one a question."""

    def __init__(self, *answers: str) -> None:
        self.answers, self.asked, self.lines = list(answers), [], []

    def ask(self, prompt: str) -> str:
        self.asked.append(prompt)
        return self.answers.pop(0) if self.answers else ""

    def say(self, line: str) -> None:
        self.lines.append(line)

    @property
    def said(self) -> str:
        return "\n".join(self.lines)


class Desk:
    """One owner's account, files and list, and the command used on them."""

    def __init__(self, settings, rows=(), ledger=None) -> None:
        self.settings, self.broker = settings, FakeBroker().set_account(rows)
        self.source = StaticUniverse(MEMBERS, LISTINGS)
        self.clock = lambda: EVEN_WEEK_WEDNESDAY
        if ledger is not None:
            write_portfolio(settings.portfolio_file, ledger)

    def use(self, *answers: str, **options) -> Terminal:
        """One use that is not refused."""
        self.terminal = Terminal(*answers)
        t = self.terminal
        self.wrote = cmd.confirm(
            self.settings, self.broker, self.source, ask=t.ask, say=t.say, now=lambda: self.clock(), **options
        )
        assert not t.answers and not tells(t.said, 4_321)
        return t

    def refused(self, match: str, *answers: str, **options) -> Terminal:
        before = self.files()
        with pytest.raises(cmd.Refused, match=match):
            self.use(*answers, **options)
        assert self.files() == before and not self.terminal.answers
        return self.terminal

    def files(self) -> dict[str, bytes]:
        root = Path(self.settings.runs_dir).parent
        return {str(p): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file() and p.suffix != ".lock"}

    @property
    def record(self) -> OutsideRecord | None:
        return read_record(Path(self.settings.outside_holdings_file))

    @property
    def on_record(self) -> list[str]:
        assert self.record is not None
        return [entry.isin for entry in self.record.entries]

    def traded(self, *rows: tuple[str, str, date]) -> None:
        lines = [",".join(TRADE_COLUMNS)]
        lines += [f"{day.isoformat()}T10:00:00+05:30,{side},{symbol},5,100.0,0,0,-500" for symbol, side, day in rows]
        Path(self.settings.trades_ledger_file).write_text("\n".join(lines) + "\n")

    def live_run(self, *orders: dict[str, str], day: date = YESTERDAY, live: bool = True) -> Path:
        """The directory of a run of ``day``, with its orders."""
        started = EVEN_WEEK_WEDNESDAY.replace(year=day.year, month=day.month, day=day.day)
        artifacts = RunArtifacts.create(self.settings.runs_dir, started=started, mode="live", settings=self.settings)
        meta = json.loads((artifacts.path / "run.json").read_text())
        meta["settings"]["ALLOW_KITE_EXECUTION"] = live
        (artifacts.path / "run.json").write_text(json.dumps(meta))
        blank = dict.fromkeys(ORDER_COLUMNS, "")
        artifacts.replace_table("orders", ORDER_COLUMNS, [blank | order for order in orders])
        return artifacts.path / "orders.csv"


def order(symbol: str, status: str = "COMPLETE", filled: str = "5", side: str = "BUY", order_id: str = "77"):
    return {
        "order_id": order_id,
        "symbol": symbol,
        "side": side,
        "requested_qty": "5",
        "status": status,
        "filled_qty": filled,
    }


@pytest.fixture
def desk(make_settings):
    def make(rows=(), ledger=None, **overrides) -> Desk:
        return Desk(make_settings(**({"allow_kite_execution": True} | overrides)), rows, ledger)

    return make


# ── what goes on the record and what comes off it ────────────────────────
def test_the_first_use_puts_the_owners_holdings_on_record_once_yes_is_typed(desk, caplog):
    d = desk([held("AAA", 10, isin=A), OWNED, OTHER, held("GONE", 0, isin="INE999000041")], {"AAA": 10})
    with caplog.at_level(logging.DEBUG, logger=LOG):
        t = d.use("yes")
    assert d.wrote and "to go on the record (2): 540000, OWNED" in t.said and "AAA" not in t.said
    assert d.record == OutsideRecord("FAKE01", (Entry(N, "540000", "", TODAY), Entry(OWN, "OWNED", "OWNED", TODAY)))
    assert read_state(d.settings.state_file) == {OUTSIDE_MARK: True}
    assert Path(d.settings.outside_holdings_file).stat().st_mode & 0o777 == 0o600
    # it sent nothing, booked nothing and made no run directory, and a symbol went to the terminal alone
    assert d.broker.orders == [] and not Path(d.settings.runs_dir).exists()
    assert not Path(d.settings.trades_ledger_file).exists() and not Path(d.settings.cash_ledger_file).exists()
    assert not [word for word in ("OWNED", "540000", "INE999", "FAKE01", "4321") if word in caplog.text]
    # the next use has nothing to add, and asks nothing
    assert d.use().asked == [] and d.wrote is False


@pytest.mark.parametrize("answer", ["", "y", "YES", "no", "yes please"])
def test_nothing_is_written_on_any_other_answer(desk, answer):
    d = desk([OWNED], {})
    d.refused("it was not confirmed", answer)
    assert d.record is None and not Path(d.settings.state_file).exists()


def test_an_entry_has_the_nse_symbol_of_a_share_and_none_for_what_is_no_share(desk):
    listings = LISTINGS | {"LISTED": Listing("INE999000058", "EQ")}
    rows = [
        held("SHARE-BE", 1, isin="INE999000025"),
        held("CCC-N1", 1, isin="INE999000066"),  # a bond of the company whose share the strategy may buy
        held("543210", 1, isin="INE999000058", exchange="BSE"),
        held("SHARE", 1, isin="INE999000025", exchange="BSE"),  # the same security again: one entry, by NSE's symbol
        held("598765", 1, isin="INE999000074", exchange="BSE"),  # the list has two symbols for it, so it names none
        OTHER,
    ]
    d = desk(rows, {})
    listings |= {symbol: Listing("INE999000074", "EQ") for symbol in ("ONE", "TWO")}
    d.source = StaticUniverse(MEMBERS, listings)
    d.use("yes")
    assert {(e.symbol, e.nse_symbol) for e in d.record.entries} == {
        ("SHARE-BE", "SHARE"),
        ("CCC-N1", ""),
        ("543210", "LISTED"),
        ("598765", ""),
        ("540000", ""),
    }


def test_what_has_no_isin_or_no_symbol_is_named_and_not_offered(desk):
    d = desk([held("NOISIN", 4_321), held("", 4_321, isin=OWN), held("BAD ISIN", 1, isin="N/A"), OTHER], {})
    t = d.use("yes")
    assert "so not offered: NOISIN" in t.said and "so not offered: a row without a name" in t.said
    assert "so not offered: BAD ISIN" in t.said and d.on_record == [N]


@pytest.mark.parametrize("ours", ["ZZZ", "CCC"])  # one the list does not have, and one with another ISIN there
def test_nothing_is_added_while_a_holding_of_the_ledger_has_no_isin_or_two(desk, ours):
    d = desk([held("CCC", 5, isin=N), OWNED], {ours: 5})
    t = d.use()
    assert not d.wrote and "Nothing is added while a holding of the ledger has no ISIN, or two" in t.said
    assert ours in t.said and "OWNED" not in t.said


def test_a_ledger_holding_the_account_has_under_no_name_is_pointed_out(desk):
    """Its ISIN may have changed, and then the row that looks like the owner's is the strategy's."""
    t = desk([OWNED, held("AAA", 10, isin=A)], {"AAA": 10, "BBB": 5}).use("yes")
    assert "In the ledger and not in the account, under this name or another: BBB" in t.said


def recorded(d: Desk, *isins: tuple[str, str], mark: bool = True) -> None:

    write_record(Path(d.settings.outside_holdings_file), on_record(*isins))
    if mark:
        save_state(d.settings.state_file, {OUTSIDE_MARK: True, "last_resize_date": "2026-01-07"})


def test_an_entry_no_longer_in_the_account_comes_off_and_the_rest_stays_as_it_was(desk):
    d = desk([OWNED, held("AAA", 10, isin=A)], {"AAA": 10})
    recorded(d, (OWN, "OWNED"), (N, "SOLD"))
    before = d.record.entries[0]
    t = d.use("yes")
    assert "To come off the record (1): SOLD" in t.said and d.record.entries == (before,)
    assert read_state(d.settings.state_file) == {OUTSIDE_MARK: True, "last_resize_date": "2026-01-07"}


def test_a_recorded_share_whose_isin_changed_comes_off_and_goes_on_in_one_use(desk):
    d = desk([held("OWNED", 4_321, isin=N)], {})
    recorded(d, (OWN, "OWNED"))
    d.use("yes")
    assert d.on_record == [N]


def test_nothing_comes_off_for_being_gone_while_a_row_has_no_isin(desk):
    d = desk([held("OWNED", 1), OTHER], {})
    recorded(d, (OWN, "OWNED"))
    t = d.use("yes")
    assert "nothing is taken off the record for being gone" in t.said
    assert set(d.on_record) == {OWN, N}


def test_a_row_without_a_share_left_is_still_a_row(desk):
    d = desk([held("OWNED", 0, isin=OWN)], {})
    recorded(d, (OWN, "OWNED"))
    d.use()
    assert not d.wrote and d.on_record == [OWN]


@pytest.mark.parametrize("name", ["OWNED", "owned", OWN])
def test_remove_takes_one_off_and_does_not_offer_it_again(desk, name):
    d = desk([OWNED, held("OWNED", 1, isin="INE999000041"), OTHER], {})
    recorded(d, (OWN, "OWNED"), (N, "KEPT"))
    t = d.use("yes", remove=name)
    assert "To come off the record (1): OWNED" in t.said and "to go on the record" not in t.said
    assert d.on_record == [N]
    d.use("yes")  # the next use offers it
    assert OWN in d.on_record


def test_remove_does_not_offer_the_stock_again_under_another_isin_or_another_exchange(desk):
    rows = [held("OWNED-BE", 1, isin="INE999000041"), held("540009", 1, isin="INE999000041", exchange="BSE"), OTHER]
    d = desk(rows, {})
    recorded(d, (OWN, "OWNED"))
    d.use("yes", remove="OWNED")
    assert d.on_record == [N]


@pytest.mark.parametrize("nse_symbol", ["", "OLD"])
@pytest.mark.parametrize("was", ["OLD", "OLD-BE"])
@pytest.mark.parametrize("now", ["OLD", "OLD-BE", "OLD-BZ"])
@pytest.mark.parametrize("exchange", ["NSE", "BSE"])
def test_remove_knows_the_stock_by_its_symbol_whatever_the_exchange_and_the_series(
    desk, nse_symbol, was, now, exchange
):
    d = desk([held(now, 1, isin="INE999000041", exchange=exchange), OTHER], {})
    gone = OutsideRecord("FAKE01", (Entry(OWN, was, nse_symbol, YESTERDAY),))
    write_record(Path(d.settings.outside_holdings_file), gone)
    d.use("yes", remove=was)
    assert d.on_record == [N]


@pytest.mark.parametrize("ours", ["OLD", "OLD-BE"])
@pytest.mark.parametrize("theirs", ["OLD", "OLD-BZ"])
def test_a_row_with_the_symbol_of_a_ledger_holding_is_not_offered_whatever_its_isin(desk, ours, theirs):
    """The holding's ISIN may have changed, and BSE's row be the first to say so."""
    d = desk([held(theirs, 4_321, isin=N, exchange="BSE"), OWNED], {ours: 5})
    d.source = StaticUniverse(MEMBERS, LISTINGS | {"OLD": Listing("INE999000041", "EQ")})
    t = d.use()
    assert not d.wrote and "has no ISIN, or two" in t.said


def test_a_ledger_holding_that_bse_alone_has_a_row_for_is_not_identified_by_it(desk):
    """A run cannot say what OLD is, by its symbol under BSE, so the command does not either (ownership_unresolved)."""
    d = desk([held("OLD", 5, isin=N, exchange="BSE"), OWNED], {"OLD": 5})
    recorded(d, ("INE999000058", "SOLD"))
    own = Ownership(d.record, tuple(d.broker.account_holdings), LISTINGS)
    assert own.of_holding("OLD") == "ownership_unresolved"
    t = d.use()
    assert not d.wrote and "has no ISIN, or two" in t.said and "Settle the portfolio file first: SOLD" in t.said
    d.refused("Settle the portfolio file first", remove="SOLD")


def test_remove_must_name_exactly_one(desk):
    d = desk([OWNED, OTHER], {})
    recorded(d, (OWN, "TWICE"), (N, "TWICE"))
    d.refused("names 0 entries", remove="NOBODY")
    d.refused("names 2 entries", remove="TWICE")


@pytest.mark.parametrize(
    "entry_of, ledger, rows",
    [
        ((A, "OTHERNAME"), {"AAA": 10}, []),  # by its ISIN
        ((OWN, "AAA"), {"AAA": 10}, []),  # by its symbol
        ((OWN, "AAA"), {"AAA-BE": 10}, []),
        ((OWN, "OWNED"), {"ZZZ": 5}, []),  # nothing says what ZZZ is
        ((OWN, "OWNED"), {"AAA": 10}, [held("AAA", 10, isin=N)]),  # nor which of its two ISINs is AAA's
    ],
)
def test_an_entry_that_is_or_may_be_a_holding_of_the_ledger_is_never_dropped(desk, entry_of, ledger, rows):
    d = desk(rows, ledger)
    recorded(d, entry_of)
    t = d.use()
    assert not d.wrote and "Settle the portfolio file first" in t.said
    d.refused("Settle the portfolio file first", remove=entry_of[0])


# ── when it writes nothing ───────────────────────────────────────────────
def broken_state(d: Desk) -> None:
    Path(d.settings.state_file).write_text("{")


def of_another_account(d: Desk) -> None:
    recorded(d, (OWN, "OWNED"))
    d.broker.account_id = "OTHER1"


def unreadable_record(d: Desk) -> None:
    Path(d.settings.outside_holdings_file).write_text("{}")


def a_link_for_a_record(d: Desk) -> None:
    Path(d.settings.outside_holdings_file).symlink_to("elsewhere.json")


def holdings_fail(d: Desk) -> None:
    d.broker.account_error = BrokerError("SECRET-MARKER")


def no_account(d: Desk) -> None:
    d.broker.account_id = ""


def no_list(d: Desk) -> None:
    d.source = StaticUniverse(MEMBERS)


def a_list_without_isins(d: Desk) -> None:
    d.source = StaticUniverse(MEMBERS, dict.fromkeys(LISTINGS, Listing("", "EQ")))


def a_list_that_fails(d: Desk) -> None:
    class Failing(StaticUniverse):
        def symbols(self):
            raise ConnectionError("SECRET-MARKER")

    d.source = Failing(MEMBERS, LISTINGS)


def traded_today(d: Desk) -> None:
    d.traded(("AAA", "SELL", TODAY))


def filled_today(d: Desk) -> None:
    d.live_run(order("AAA", side="SELL"), day=TODAY)


def unanswered_today(d: Desk) -> None:
    d.live_run(order("AAA", status="SENDING", filled="", order_id=""), day=TODAY)


@pytest.mark.parametrize(
    "arrange, why",
    [
        (no_account, "did not say whose account"),
        (of_another_account, "the record of another account"),
        (unreadable_record, "Put it back from a backup, or move it away"),
        (a_link_for_a_record, "Put it back from a backup, or move it away"),
        (broken_state, "strategy_state.json cannot be read exactly"),
        (holdings_fail, "holdings could not be read"),
        (no_list, "NSE's list could not be read, or has no ISINs"),
        (a_list_without_isins, "NSE's list could not be read, or has no ISINs"),
        (a_list_that_fails, "NSE's list could not be read, or has no ISINs"),
        (traded_today, "a trade was booked today"),
        (filled_today, "an order of a live run today may have filled"),
        (unanswered_today, "an order of a live run today may have filled"),
    ],
)
def test_it_writes_nothing_and_says_why(desk, caplog, arrange, why):
    d = desk([OWNED], {"AAA": 10})
    arrange(d)
    t = d.refused(why)
    assert t.asked == [] and "OWNED" not in t.said and "SECRET-MARKER" not in t.said + caplog.text


def test_an_order_of_today_that_filled_nothing_and_a_paper_one_stand_in_nobodys_way(desk):
    d = desk([OWNED], {})
    d.live_run(order("AAA", status="REJECTED", filled="0"), day=TODAY)
    d.live_run(order("AAA"), day=TODAY, live=False)
    d.traded(("AAA", "BUY", YESTERDAY))
    d.use("yes")
    assert d.on_record == [OWN]


HEAD, ROW = ",".join(ORDER_COLUMNS), "77,AAA,BUY,MARKET,,5,COMPLETE,5,100.0,,1,0.5"
TRADES, TRADE = ",".join(TRADE_COLUMNS), "2026-01-07T10:00:00+05:30,BUY,AAA,5,100.0,0,0,-500"


@pytest.mark.parametrize("which", ["portfolio_file", "out_file"])
@pytest.mark.parametrize(
    "text",
    ["AAA", "AAA,1.5", "AAA,", "AAA,-1", "AAA,0", "AAA,1e2", "AAA,5\nAAA,5", "AAA,5\n aaa ,6", ",5", "AAA,5,", "\n"],
)
def test_a_portfolio_file_with_a_row_that_is_no_holding_is_not_read(desk, which, text):
    d = desk([OWNED], {})
    Path(getattr(d.settings, which)).write_text(text + "\n")
    d.refused("cannot be read exactly")


@pytest.mark.parametrize(
    "text",
    [
        "",
        TRADES.replace("side,", ""),
        f"{TRADES},qty",
        f"{TRADES}\n{TRADE},",
        f"{TRADES}\n{TRADE.rsplit(',', 1)[0]}",
        f"{TRADES}\n{TRADE.replace(',5,', ',5.0,')}",
        f"{TRADES}\n{TRADE.replace('BUY', 'BOUGHT')}",
        f"{TRADES}\n{TRADE.replace('2026-01-07T10', 'yesterday')}",
        f"{TRADES}\n{TRADE.replace('AAA', '')}",
        f"{TRADES}\n{TRADE.replace('AAA', chr(34) + 'AAA')}",
    ],
)
def test_a_trades_ledger_that_is_not_wholly_readable_is_not_read(desk, text):
    d = desk([OWNED], {})
    Path(d.settings.trades_ledger_file).write_text(text + "\n")
    d.refused("trades_ledger.csv cannot be read exactly")


@pytest.mark.parametrize(
    "text",
    [
        "",
        HEAD.replace("status,", ""),
        f"{HEAD},status",
        f"{HEAD}\n{ROW},",
        f"{HEAD}\n{ROW.rsplit(',', 1)[0]}",
        f"{HEAD}\n{ROW.replace('COMPLETE,5', 'COMPLETE,5.0')}",
        f"{HEAD}\n{ROW.replace('COMPLETE,5', 'COMPLETE,-5')}",
        f"{HEAD}\n{ROW.replace('MARKET,,5', 'MARKET,,')}",
        f"{HEAD}\n{ROW.replace('COMPLETE', '')}",
        f"{HEAD}\n{ROW.replace('AAA', '')}",
        f"{HEAD}\n{ROW.replace('BUY', '')}",
    ],
)
def test_a_live_runs_orders_that_are_not_wholly_readable_are_not_read(desk, text):
    d = desk([OWNED], {})
    path = d.live_run(order("AAA"), day=date(2025, 6, 4))  # however long ago
    path.write_text(text + "\n")
    d.refused("orders.csv cannot be read exactly")
    path.unlink()  # a live run sends no order without its row, so no table is no order
    path.symlink_to("elsewhere.csv")
    d.refused("orders.csv cannot be read exactly")
    (path.parent / "elsewhere.csv").write_text(HEAD + "\n")  # nor is one followed: it is not the table the run left
    d.refused("orders.csv cannot be read exactly")
    path.unlink()
    d.use("yes")
    assert d.on_record == [OWN]


def test_a_date_that_leads_nowhere_among_the_runs_is_no_reason_to_say_there_were_none(desk):
    d = desk([OWNED], {})
    d.live_run(order("OWNED"), day=YESTERDAY)
    (Path(d.settings.runs_dir) / "2020-01-01").symlink_to("nowhere")
    d.refused("cannot be read exactly")


def test_a_run_that_cannot_be_looked_at_is_no_run_without_orders(desk):
    d = desk([OWNED], {})
    d.live_run()
    day = Path(d.settings.runs_dir) / YESTERDAY.isoformat()
    (day / ".DS_Store").write_text("no run at all")
    d.use("yes")
    (day / "101500-live").symlink_to("nowhere")
    d.refused("101500-live cannot be read exactly")


def test_a_state_file_or_a_portfolio_that_is_a_link_is_read_through_it_and_a_dangling_one_is_not(desk, tmp_path):
    d = desk([OWNED, held("AAA", 10, isin=A)], None)
    kept = tmp_path / "kept.csv"
    write_portfolio(str(kept), {"AAA": 10})
    Path(d.settings.portfolio_file).symlink_to(kept)
    d.use("yes")
    assert d.on_record == [OWN]
    kept.unlink()
    d.refused("current_portfolio.csv cannot be read exactly")


def test_a_strategy_that_has_traded_needs_its_portfolio_file_and_one_that_has_not_does_not(desk):
    d = desk([OWNED])
    write_portfolio(d.settings.out_file, {})
    d.traded()
    d.live_run(order("AAA", status="REJECTED", filled="0"))
    d.use("yes")  # the first use, before the first trade
    assert d.on_record == [OWN]
    d.traded(("AAA", "BUY", YESTERDAY))
    d.refused("there is no .*current_portfolio.csv, and .*trades_ledger.csv says that the strategy has traded")
    d.traded()
    write_portfolio(d.settings.out_file, {"AAA": 10})
    d.refused("there is no .*current_portfolio.csv, and .*next_portfolio.csv says that the strategy has traded")


def test_two_portfolio_files_that_differ_need_the_owners_word_that_the_last_run_was_promoted(desk):
    d = desk([OWNED, held("AAA", 10, isin=A)], {"AAA": 10, "BBB": 5})
    write_portfolio(d.settings.out_file, {"AAA": 12, "BBB": 5, "CCC": 3})
    t = d.refused("has first to be promoted", "yes")
    assert "  AAA: 10 in the first, 12 in the second" in t.said and "  CCC: 0 in the first, 3 in the second" in t.said
    assert "BBB:" not in t.said and "OWNED" not in t.said and len(t.asked) == 1
    d.use("promoted", "yes")
    assert d.on_record == [OWN]


# ── a stock the strategy's own records have a purchase of ────────────────
def bought(d: Desk) -> None:
    d.traded(("CCC", "BUY", YESTERDAY), ("CCC", "SELL", YESTERDAY))


def held_after(d: Desk) -> None:
    write_portfolio(d.settings.out_file, {"CCC-BE": 5})


def ordered(d: Desk) -> None:
    d.live_run(order("CCC"))


@pytest.mark.parametrize(
    "arrange, where, answers",
    [
        (bought, "the trades ledger", ["yes"]),
        (held_after, "next_portfolio.csv", ["promoted", "yes"]),
        (ordered, "orders.csv of", ["yes"]),
    ],
)
@pytest.mark.parametrize("row", [held("CCC", 4_321, isin=C), held("540001", 4_321, isin=C, exchange="BSE")])
def test_a_stock_the_strategy_bought_is_not_offered_unless_the_owner_names_it(desk, arrange, where, answers, row):
    d = desk([row, OWNED], {})
    arrange(d)
    t = d.use(*answers)
    assert f"{row.tradingsymbol}: not offered" in t.said and where in t.said and "current_portfolio.csv" in t.said
    assert f"--mine {row.tradingsymbol}" in t.said and d.on_record == [OWN]
    t = d.use(*answers, mine="ccc" if row.exchange == "NSE" else "540001")
    assert "not offered" not in t.said and set(d.on_record) == {OWN, C}


def test_a_share_bought_under_an_isin_it_no_longer_has_is_known_by_its_symbol(desk):
    d = desk([held("CCC", 4_321, isin=N)], {})
    d.source = StaticUniverse(MEMBERS, LISTINGS)  # the list still gives the old one
    bought(d)
    assert "CCC: not offered" in d.use().said and not d.wrote


def test_a_purchase_is_known_by_whatever_row_the_account_has_of_it(desk):
    """NSE's list has OLD no more; a row without a share left says that the BSE holding is it."""
    d = desk([held("OLD-BE", 0, isin=N), OTHER], {})
    d.live_run(order("OLD", status="SENDING", filled=""))
    assert "540000: not offered" in d.use().said and not d.wrote
    d.use("booked", "yes", mine="540000")
    assert d.on_record == [N]


@pytest.mark.parametrize(
    "rows, offered",
    [
        ([held("OLD", 4_321, isin=N, exchange="BSE")], "OLD"),
        ([held("NEW", 4_321, isin=N), held("OLD", 0, isin=N, exchange="BSE")], "NEW"),
        (  # by way of a third row: MID has two ISINs, and OLD the second of them
            [
                held("MID", 4_321, isin=N, exchange="BSE"),
                held("MID", 0, isin="INE999000041", exchange="BSE"),
                held("OLD", 0, isin="INE999000041", exchange="BSE"),
            ],
            "MID",
        ),
    ],
)
def test_a_purchase_is_known_by_the_symbol_bse_has_for_it(desk, rows, offered):
    d = desk(rows, {})
    d.live_run(order("OLD-BE", status="SENDING", filled=""))
    assert f"{offered}: not offered" in d.use().said and not d.wrote
    d.refused("what became of that order", "yes", mine=offered)


def test_a_purchase_the_list_gives_no_isin_for_is_pointed_out(desk):
    d = desk([OWNED], {})
    d.traded(("OLDNAME", "BUY", YESTERDAY))
    d.live_run(order("NEVERHELD", status="REJECTED", filled="0"))
    assert "gives no ISIN for" in d.use("yes").said and "OLDNAME" in d.terminal.said
    assert "NEVERHELD" not in d.terminal.said


def test_a_sale_and_an_order_that_filled_nothing_are_no_purchase(desk):
    d = desk([held("CCC", 4_321, isin=C)], {})
    d.traded(("CCC", "SELL", YESTERDAY))
    d.live_run(order("CCC", status="CANCELLED", filled="0"), order("CCC", side="SELL"))
    d.use("yes")
    assert d.on_record == [C]


def test_mine_must_name_exactly_one_of_those_not_offered(desk):
    d = desk([held("CCC", 1, isin=C), OWNED], {})
    bought(d)
    d.refused("--mine OWNED names 0", mine="OWNED")
    d.refused("--mine NOBODY names 0", mine="NOBODY")


@pytest.mark.parametrize("answers", [["nothing filled", "booked"], ["booked", "nothing filled"]])
def test_each_order_without_a_verdict_is_answered_for(desk, answers):
    d = desk([held("CCC", 4_321, isin=C)], {})
    d.live_run(
        order("CCC", status="SENDING", filled="", order_id=""),
        order("CCC"),  # this one says what became of it
        order("CCC", status="CANCELLED", filled="2"),  # and this one
        order("BBB", status="SENDING", filled=""),  # another stock's
        order("CCC", status="COMPLETE", filled="", order_id="88"),
    )
    t = d.use(*answers, "yes", mine="CCC")
    assert d.on_record == [C] and len(t.asked) == 3
    run_of = f"{YESTERDAY.isoformat()}/"
    assert t.said.count(f"the run {run_of}") == 2 and f"to buy 5 on {YESTERDAY.isoformat()}" in t.said
    assert "(row 1 of its orders.csv, no order id)" in t.said and "(row 5 of its orders.csv, order id 88)" in t.said
    assert "Kite's order book covers one day" in t.said and "Console's tradebook or the contract note" in t.said
    assert "deleted from the runs directory was not looked at" in t.said


@pytest.mark.parametrize("answers", [["yes"], [""], ["nothing filled", "yes"], ["filled"], ["BOOKED"]])
def test_no_other_answer_goes_on(desk, answers):
    d = desk([held("CCC", 4_321, isin=C)], {})
    d.live_run(order("CCC", status="SENDING", filled=""), order("CCC", status="OPEN", filled="0"))
    d.refused("what became of that order", *answers, mine="CCC")


# ── a lost record ────────────────────────────────────────────────────────
def test_a_lost_record_is_made_again_only_once_the_ledger_is_said_to_be_the_strategys(desk):
    d = desk([held("AAA", 10, isin=A), OWNED], {"AAA": 10, "BBB": 5})
    save_state(d.settings.state_file, {OUTSIDE_MARK: True})
    t = d.refused("has first to be settled", "yes")
    assert "  AAA: 10" in t.said and "  BBB: 5" in t.said and "OWNED" not in t.said and len(t.asked) == 1
    d.use("strategy", "yes")
    assert d.on_record == [OWN]


def test_a_lost_record_with_nothing_to_put_on_it_is_made_again_all_the_same(desk):
    d = desk([], {})
    save_state(d.settings.state_file, {OUTSIDE_MARK: True})
    t = d.use("yes")
    assert d.record == OutsideRecord("FAKE01") and "The record is made again, with no holding on it" in t.said
    d.use()
    assert not d.wrote


def test_a_record_put_back_needs_no_answer(desk):
    d = desk([OWNED], {"AAA": 10})
    recorded(d, (OWN, "OWNED"))
    assert d.use().asked == [] and not d.wrote


def test_a_record_without_the_mark_gets_it_with_the_next_write(desk):
    d = desk([OWNED, OTHER], {})
    recorded(d, (OWN, "OWNED"), mark=False)
    save_state(d.settings.state_file, {"last_resize_date": "2026-01-07"})  # which it keeps
    d.use("yes")
    assert read_state(d.settings.state_file) == {OUTSIDE_MARK: True, "last_resize_date": "2026-01-07"}
    assert set(d.on_record) == {OWN, N}


# ── the command and a run ────────────────────────────────────────────────
class Meanwhile(Terminal):
    """A terminal at which something happens while the owner reads."""

    def __init__(self, happens, *answers: str) -> None:
        super().__init__(*answers)
        self.happens = happens

    def ask(self, prompt: str) -> str:
        if "yes" in prompt:
            self.happens()
        return super().ask(prompt)


def rewrite(path: str | Path, old: str, new: str) -> None:
    text = Path(path).read_text()
    assert old in text
    Path(path).write_text(text.replace(old, new))


CHANGES = {
    "the holdings": lambda d: d.broker.set_account([OWNED]),
    "the ledger": lambda d: write_portfolio(d.settings.portfolio_file, {"AAA": 9}),
    "the next portfolio": lambda d: write_portfolio(d.settings.out_file, {"AAA": 10}),
    "a trade": lambda d: d.traded(("CCC", "BUY", YESTERDAY)),
    "a trade's quantity": lambda d: rewrite(d.settings.trades_ledger_file, "AAA,5,", "AAA,6,"),
    "a trade's price": lambda d: rewrite(d.settings.trades_ledger_file, ",100.0,", ",100.5,"),
    "an order": lambda d: d.live_run(order("CCC", status="SENDING", filled="")),
    "an order's price": lambda d: rewrite(next(Path(d.settings.runs_dir).rglob("orders.csv")), ",100.0,", ",100.5,"),
    "the state": lambda d: save_state(d.settings.state_file, {"last_resize_date": "2026-01-07"}),
    "the record": lambda d: recorded(d, (N, ""), mark=False),
    "the list": lambda d: d.source._listings.update(NEW=Listing(OWN, "EQ")),
    "the day": lambda d: setattr(d, "clock", lambda: EVEN_WEEK_WEDNESDAY + timedelta(days=1)),
}


@pytest.mark.parametrize("what", CHANGES)
def test_an_input_that_changed_while_the_owner_read_stops_the_write(desk, what):
    d = desk([OWNED, OTHER], {"AAA": 10})
    d.traded(("AAA", "BUY", YESTERDAY))
    d.live_run(order("AAA") | {"average_price": "100.0"})
    t = Meanwhile(lambda: CHANGES[what](d), "yes")
    with pytest.raises(cmd.Refused, match="has changed since it was shown"):
        cmd.confirm(d.settings, d.broker, d.source, ask=t.ask, say=t.say, now=lambda: d.clock())
    assert OUTSIDE_MARK not in read_state(d.settings.state_file)
    assert d.record is None or d.on_record == [N]


def test_the_command_does_not_write_beside_a_run_and_a_run_does_not_start_beside_the_command(desk, monkeypatch):
    monkeypatch.setattr(files, "LOCK_WAIT_S", 0.05)
    d = desk([OWNED], {})
    with beside_the_command(d.settings), pytest.raises(OutsideRecordError, match="is going"):
        d.use("yes")
    assert d.record is None and not Path(d.settings.state_file).exists()
    with cmd.exclusively(d.settings):
        with pytest.raises(OutsideRecordError, match="is going"):  # another use of the command
            d.use("yes")
        with pytest.raises(OutsideRecordError, match="is writing the record"), beside_the_command(d.settings):
            pass
    d.use("yes")
    assert d.on_record == [OWN]


def test_the_lock_is_not_held_while_the_owner_reads(desk, monkeypatch):
    monkeypatch.setattr(files, "LOCK_WAIT_S", 0.05)
    d = desk([OWNED], {})
    seen = []

    def a_run():
        with beside_the_command(d.settings):
            seen.append("ran")

    t = Meanwhile(a_run, "yes")
    assert cmd.confirm(d.settings, d.broker, d.source, ask=t.ask, say=t.say, now=lambda: d.clock())
    assert seen == ["ran"]


def test_of_two_uses_at_once_one_writes_and_the_other_starts_again(desk):
    d = desk([OWNED], {})
    both = threading.Barrier(2)
    outcomes = []

    def use():
        t = Meanwhile(both.wait, "yes")
        try:
            outcomes.append(cmd.confirm(d.settings, d.broker, d.source, ask=t.ask, say=t.say, now=lambda: d.clock()))
        except cmd.Refused as exc:
            outcomes.append(str(exc))

    threads = [threading.Thread(target=use) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(map(str, outcomes)) == ["True", "something it goes by has changed since it was shown. Start again"]
    assert d.on_record == [OWN]


def test_a_write_cut_short_after_the_mark_reads_as_a_lost_record_and_one_before_it_as_none(
    desk, make_context, monkeypatch
):
    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    d = desk([OWNED], {})
    with monkeypatch.context() as patch:
        patch.setattr(cmd, "save_state", full)
        d.refused("could not be written \\(OSError\\)", "yes")
    with monkeypatch.context() as patch:
        patch.setattr(cmd, "write_record", full)
        with pytest.raises(cmd.Refused, match="could not be written"):
            d.use("yes")
    assert read_state(d.settings.state_file) == {OUTSIDE_MARK: True} and d.record is None
    with pytest.raises(OutsideRecordError, match="says that it was made"):
        record_of(make_context(d.broker, allow_kite_execution=True))
    d.use("yes")  # the ledger is empty, so there is nothing to ask about it
    assert d.on_record == [OWN]


def test_a_record_that_would_not_read_back_is_refused_before_the_mark(desk):
    d = desk([held("540001", 1, isin=OWN, exchange="BSE")], {})
    d.source = StaticUniverse(MEMBERS, LISTINGS | {"ODD NAME": Listing(OWN, "EQ")})
    d.refused("could not be written \\(ValueError\\)", "yes")
    assert not Path(d.settings.state_file).exists()


def test_a_run_after_the_command_buys_and_the_one_before_it_did_not(make_context):
    """The account of the owner's: shares of theirs beside the strategy's, nothing set by hand but the two answers."""
    broker = account(bull_market(DRIFTS), OWNED, OTHER)
    ctx = ready(make_context, broker, None, plan_only=True)
    run(ctx)
    assert entry(ctx)["causes"] == ["broker_only"] and "SKIP:reconcile" in decisions(ctx, "candidates").values()
    t = Terminal("yes")
    source = StaticUniverse(MEMBERS, LISTINGS)
    assert cmd.confirm(ctx.settings, broker, source, ask=t.ask, say=t.say, now=ctx.now)
    ctx = ready(make_context, broker, None)
    run(ctx)
    assert (entry(ctx)["causes"], entry(ctx)["outside"]) == ([], 2)
    assert sent(broker) == UNHINDERED


# ── the command line ─────────────────────────────────────────────────────
@pytest.fixture(autouse=True)
def no_console_handler(monkeypatch):
    """``main`` puts a handler on the package's logger, which would outlive its test."""
    monkeypatch.setattr(cmd, "configure_logging", lambda level: None)


@pytest.fixture
def command(desk, monkeypatch):
    """``main`` with a login that gives the fake broker, and a terminal at both ends."""
    d = desk([OWNED], {})
    monkeypatch.setattr(cmd.Settings, "from_env", classmethod(lambda cls: d.settings))
    monkeypatch.setattr(cmd, "authenticate", lambda settings: d.broker)
    monkeypatch.setattr(cmd, "NseArchives", lambda settings: d.source)
    monkeypatch.setattr(cmd, "_is_terminal", lambda stream: True)
    return d


def answers(monkeypatch, *given: str) -> None:
    left = list(given)

    def one(prompt=""):
        print(prompt)
        if not left:
            raise EOFError
        return left.pop(0)

    monkeypatch.setattr("builtins.input", one)


def test_main_writes_on_yes_and_exits_0_and_on_anything_else_1(command, monkeypatch, capsys):
    answers(monkeypatch)  # the end of the input, as Ctrl-D gives it
    assert cmd.main([]) == 1 and command.record is None
    assert "The record was not written: it was not confirmed" in capsys.readouterr().out
    answers(monkeypatch, " yes ")
    assert cmd.main([]) == 0 and command.on_record == [OWN]
    out = capsys.readouterr()
    assert "Written: 1 holding(s) on record" in out.out and "OWNED" in out.out and "OWNED" not in out.err
    assert cmd.main([]) == 0 and "Nothing to write" in capsys.readouterr().out
    answers(monkeypatch, "yes")
    assert cmd.main(["--remove", "OWNED"]) == 0 and command.on_record == []
    assert cmd.main(["--mine", "OWNED"]) == 1


@pytest.mark.parametrize("piped", ["stdin", "stdout"])
def test_without_a_terminal_at_both_ends_it_does_not_even_log_in(command, monkeypatch, caplog, piped):
    monkeypatch.setattr(cmd, "_is_terminal", lambda stream: stream is not getattr(sys, piped))
    monkeypatch.setattr(cmd, "authenticate", lambda settings: pytest.fail("logged in"))
    assert cmd.main([]) == 1 and "run it in one" in caplog.text


def test_what_stands_for_a_terminal_elsewhere_is_none_here(command, monkeypatch, caplog):
    """The login takes PyCharm's console for one (ADR-005), by a variable that says nothing of a redirected output."""
    monkeypatch.undo()
    monkeypatch.setenv("PYCHARM_HOSTED", "1")
    monkeypatch.setattr(cmd, "configure_logging", lambda level: None)
    monkeypatch.setattr(cmd.Settings, "from_env", classmethod(lambda cls: command.settings))
    monkeypatch.setattr(cmd, "authenticate", lambda settings: pytest.fail("logged in"))
    assert cmd.main([]) == 1 and "run it in one" in caplog.text
    with open(os.devnull) as closed:
        pass
    assert not cmd._is_terminal(None) and not cmd._is_terminal(closed)


def test_an_error_of_kites_ends_it_without_its_words(command, monkeypatch, caplog, capsys):
    words = "SECRET-MARKER said Kite"  # not on the line that raises, which the frames show

    def refused(settings):
        raise PermissionException(words, code=403)

    monkeypatch.setattr(cmd, "authenticate", refused)
    assert cmd.main([]) == 1
    printed = capsys.readouterr()
    assert "The record was not written" in caplog.text
    assert "SECRET-MARKER" not in caplog.text + printed.out + printed.err


def test_an_interrupt_leaves_without_the_error_being_handled(command, monkeypatch):
    def interrupted(settings):
        try:
            raise PermissionException("SECRET-MARKER said Kite", code=403)
        except PermissionException:
            raise KeyboardInterrupt  # noqa: B904  (the point: Ctrl-C while the error is being handled)

    monkeypatch.setattr(cmd, "authenticate", interrupted)
    with pytest.raises(KeyboardInterrupt) as raised:
        cmd.main([])
    assert raised.value.__context__ is None


def test_a_setting_that_is_wrong_is_2(monkeypatch):
    def wrong(cls):
        raise cmd.SettingsError("CUT_OFF_PCT")

    monkeypatch.setattr(cmd.Settings, "from_env", classmethod(wrong))
    assert cmd.main([]) == 2
