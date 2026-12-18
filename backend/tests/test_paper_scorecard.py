"""Paper-trading scorecard: per-day books, across-days verdicts."""
from app.api.paper_scorecard import MIN_DAYS_FOR_A_CLAIM, build_scorecard, cluster_t, parse_nifty


def _t(day, book="session", sym="AAA", pnl_pct=0.5, pnl_abs=100.0, entry=100.0, exit_=100.5,
       closed="10:30", reason="target", opened="10:00"):
    return {"day": day, "book": book, "symbol": sym, "opened": opened, "closed": closed,
            "pnl_pct": pnl_pct, "pnl_abs": pnl_abs, "entry_price": entry, "exit_price": exit_,
            "exit_reason": reason}


def test_cluster_t_refuses_a_verdict_below_twenty_days():
    s = cluster_t([1.0, 2.0, 3.0])
    assert s["n_days"] == 3 and s["t"] is not None
    assert s["verdict"].startswith("insufficient sample (3 days of 20)")


def test_cluster_t_calls_a_strong_long_sample_and_ignores_none():
    s = cluster_t([1.0 + 0.1 * (i % 3) for i in range(MIN_DAYS_FOR_A_CLAIM)] + [None])
    assert s["n_days"] == MIN_DAYS_FOR_A_CLAIM
    assert s["verdict"] == "established positive"
    assert cluster_t([])["verdict"] == "no data"


def test_each_day_is_one_observation_not_each_trade():
    # Day 1: ten small wins. Day 2: one big loss. Pooled by trade it looks good;
    # by day it is one up day and one down day.
    rows = [_t("2026-12-16", sym=f"S{i}", pnl_pct=0.2, pnl_abs=20) for i in range(10)]
    rows.append(_t("2026-12-17", pnl_pct=-1.5, pnl_abs=-500, reason="stop"))
    out = build_scorecard(rows, {}, "2026-12-18", False)
    s = out["summary"]
    assert s["n_days"] == 2 and s["trades"] == 11 and s["wins"] == 10
    assert s["per_trade_net"]["n_days"] == 2
    assert abs(s["per_trade_net"]["mean"] - (0.2 - 1.5) / 2) < 1e-9
    assert s["days_positive"] == 1


def test_books_are_kept_apart_and_exits_compare_price_returns():
    rows = [
        _t("2026-12-18", "session", "M", pnl_pct=1.0, pnl_abs=367, entry=100, exit_=101.2, reason="trail_lock"),
        _t("2026-12-18", "executor", "M", pnl_pct=0.4, pnl_abs=21, entry=100, exit_=100.4, reason="take_profit"),
    ]
    out = build_scorecard(rows, {"2026-12-18": -0.01}, "2026-12-19", False)
    d = out["days"][0]
    assert d["session"]["n"] == 1 and d["executor"]["n"] == 1
    assert d["session"]["pnl_abs"] == 367 and d["executor"]["pnl_abs"] == 21
    assert d["nifty_o2c"] == -0.01
    ex = out["summary"]["session_minus_executor_exits"]
    assert ex["n_days"] == 1 and abs(ex["mean"] - 0.8) < 1e-9    # 1.2 - 0.4, before charges
    assert d["exit_pairs"] == 1
    # The headline counts the session book only.
    assert out["summary"]["trades"] == 1 and out["summary"]["pnl_abs"] == 367


def test_today_counts_only_once_the_day_is_final():
    rows = [_t("2026-12-18"), _t("2026-12-17", pnl_pct=-1.0, pnl_abs=-50)]
    during = build_scorecard(rows, {}, "2026-12-18", False)
    assert [d["final"] for d in during["days"]] == [True, False]
    assert during["summary"]["n_days"] == 1
    after = build_scorecard(rows, {}, "2026-12-18", True)
    assert after["summary"]["n_days"] == 2


def test_open_trades_are_shown_but_not_scored():
    rows = [_t("2026-12-18", sym="A"), _t("2026-12-18", sym="B", closed=None, pnl_pct=None, pnl_abs=None, exit_=None)]
    out = build_scorecard(rows, {}, "2026-12-18", True)
    b = out["days"][0]["session"]
    assert b["n"] == 1 and b["open"] == 1
    assert len(out["days"][0]["trades"]) == 2


def test_non_trading_days_are_left_out_and_named():
    # 2026-11-24 is an NSE holiday (Guru Nanak Jayanti); paper replayed the prior tape.
    rows = [_t("2026-11-24", pnl_abs=-59, pnl_pct=-0.13), _t("2026-11-25")]
    out = build_scorecard(rows, {}, "2026-12-18", True)
    assert [d["day"] for d in out["days"]] == ["2026-11-25"]
    assert out["summary"]["skipped_non_trading_days"] == ["2026-11-24"]


def test_exit_reasons_are_tallied_over_final_session_trades():
    rows = [_t("2026-12-16", sym="A", reason="stop", pnl_pct=-1.7, pnl_abs=-566),
            _t("2026-12-16", sym="B", reason="stop", pnl_pct=-1.7, pnl_abs=-565),
            _t("2026-12-16", sym="C", reason="target", pnl_pct=2.7, pnl_abs=891),
            _t("2026-12-16", "executor", sym="C", reason="stop_loss", pnl_pct=-0.2, pnl_abs=-10)]
    by = {r["reason"]: r for r in build_scorecard(rows, {}, "2026-12-18", True)["summary"]["by_exit_reason"]}
    assert set(by) == {"stop", "target"}
    assert by["stop"]["n"] == 2 and by["stop"]["wins"] == 0
    assert by["target"]["pnl_abs"] == 891


def test_no_trades_gives_an_empty_record():
    out = build_scorecard([], {}, "2026-12-18", True)
    assert out["days"] == [] and out["summary"]["n_days"] == 0
    assert out["summary"]["per_trade_net"]["verdict"] == "no data"


def test_parse_nifty_open_to_close_by_ist_day():
    chart = {"chart": {"result": [{"timestamp": [1766029500, 1766115900],   # 2025-12-18/19 09:15 IST
                                   "indicators": {"quote": [{"open": [100.0, None], "close": [101.0, 50.0]}]}}]}}
    assert parse_nifty(chart) == {"2025-12-18": 1.0}
    assert parse_nifty({}) == {}


def test_exit_gap_pairs_the_same_stock_not_the_whole_book():
    # The session took three trades; the executor copied only one of them.
    rows = [_t("2026-12-18", sym="A", entry=100, exit_=103),
            _t("2026-12-18", sym="B", entry=100, exit_=98),
            _t("2026-12-18", sym="C", entry=100, exit_=97),
            _t("2026-12-18", "executor", sym="A", entry=100, exit_=101)]
    d = build_scorecard(rows, {}, "2026-12-19", False)["days"][0]
    assert d["exit_pairs"] == 1 and abs(d["exit_gap"] - 2.0) < 1e-9    # A only: 3 - 1


def test_a_day_without_copies_has_no_exit_gap():
    d = build_scorecard([_t("2026-10-27")], {}, "2026-12-18", True)
    assert d["days"][0]["exit_gap"] is None
    assert d["summary"]["session_minus_executor_exits"]["n_days"] == 0
