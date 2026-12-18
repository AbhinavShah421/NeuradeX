"""Gap board: filters must match the study, thin auctions must not rank, and
grading must use the official open, a same-day control and cash days."""
from app.workers import gap_board as gb


def _pre(sym, iep, pc, qty=10_000):
    return {"symbol": sym, "iep": iep, "prev_close": pc, "auction_qty": qty}


VOL = {s: 1_000_000 for s in ("A", "B", "C", "D", "E", "THIN", "PENNY", "LOCKED", "ILLIQ")}
VOL["ILLIQ"] = 100_000


def test_parse_preopen_keeps_eq_rows_with_a_price():
    payload = {"data": [
        {"metadata": {"symbol": "abc", "series": "EQ", "iep": 105, "previousClose": 100, "finalQuantity": 5000}},
        {"metadata": {"symbol": "SME1", "series": "SM", "iep": 50, "previousClose": 40, "finalQuantity": 1}},
        {"metadata": {"symbol": "ZERO", "series": "EQ", "iep": 0, "previousClose": 10, "finalQuantity": 0}},
    ]}
    assert gb.parse_preopen(payload) == [{"symbol": "ABC", "iep": 105.0, "prev_close": 100.0,
                                          "auction_qty": 5000.0}]
    assert gb.parse_preopen(None) == [] and gb.parse_preopen({"data": "x"}) == []


def test_board_applies_study_filters_and_ranks_by_gap():
    pre = [_pre("A", 90, 100), _pre("B", 95, 100), _pre("C", 108, 100), _pre("D", 102, 100),
           _pre("THIN", 70, 100, qty=1),          # one share matched: not a real gap
           _pre("PENNY", 20, 25),                 # under Rs 30
           _pre("LOCKED", 80, 100),               # -20%: circuit-locked open
           _pre("ILLIQ", 85, 100),                # below 300k average volume
           _pre("UNKNOWN", 80, 100)]              # no volume history
    b = gb.build_board(pre, VOL)
    assert [e["symbol"] for e in b["gap_down"]] == ["A", "B"]
    assert [e["symbol"] for e in b["gap_up"]] == ["C", "D"]
    assert b["eligible"] == 4 and b["eligible_symbols"] == ["A", "B", "C", "D"]


def test_avg_volumes_needs_three_sessions():
    hist = [{"A": {"volume": 1}, "B": {"volume": 9}}, {"A": {"volume": 2}}, {"A": {"volume": 3}}]
    assert gb.avg_volumes(hist) == {"A": 2.0}


def test_label_uses_filings_and_flags_results():
    b = gb.build_board([_pre("A", 90, 100), _pre("C", 108, 100)], VOL)
    gb.label(b, {"A": [{"category": "Integrated Filing- Financial", "results": True, "at": "t"}]},
             {"C": [{"event_type": "order_win", "direction": "positive", "materiality": 3, "summary": "s"}]})
    a, c = b["gap_down"][0], b["gap_up"][0]
    assert (a["has_filing"], a["has_results"]) == (True, True)
    assert (c["has_filing"], c["news"][0]["event_type"]) == (False, "order_win")


def _bhav(field_n=60):
    bhav = {f"F{i}": {"open": 100, "close": 100, "prev_close": 100} for i in range(field_n)}
    bhav.update({"A": {"open": 91, "close": 92.82, "prev_close": 100},    # +2.0% o2c
                 "B": {"open": 95, "close": 95.0, "prev_close": 100},     # 0.0%
                 "C": {"open": 108, "close": 106.92, "prev_close": 100}})  # -1.0%
    return bhav


def test_grade_uses_official_open_and_same_day_field():
    b = gb.build_board([_pre("A", 90, 100), _pre("B", 95, 100), _pre("C", 108, 100)], VOL)
    b["eligible_symbols"] += [f"F{i}" for i in range(60)]
    gb.label(b, {"A": [{"category": "x", "results": False}]}, {})
    g = gb.grade_day(b, _bhav())
    a = next(r for r in g["gap_down"] if r["symbol"] == "A")
    assert a["o2c"] == 2.0 and a["official_gap_pct"] == -9.0 and a["has_filing"] is True
    assert g["mkt_o2c"] == round((2.0 + 0.0 - 1.0) / 63, 3)
    assert g["fidelity"]["gap_down"] == 2 and g["fidelity"]["gap_up"] == 1


def test_grade_refuses_without_a_real_field():
    b = gb.build_board([_pre("A", 90, 100)], VOL)
    assert gb.grade_day(b, {}) is None
    assert gb.grade_day(b, {"A": {"open": 90, "close": 91, "prev_close": 100}}) is None


def test_aggregate_counts_days_and_treats_empty_filter_days_as_cash():
    day = {"gap_down": [{"o2c": 1.0, "lift": 0.5, "has_filing": True},
                        {"o2c": 2.0, "lift": 1.5, "has_filing": True}],
           "gap_up": [], "fidelity": {"gap_down": 10, "gap_up": 10}}
    agg = gb.aggregate([day, day])
    gd = agg["gap_down"]
    assert gd["portfolio_net_all"]["n_days"] == 2
    assert gd["portfolio_net_all"]["mean_lift"] == round(1.5 - gb.COST_PCT, 4)
    # Every pick had a filing, so the no-filing portfolio sat in cash.
    assert gd["portfolio_net_no_filing"]["mean_lift"] == 0.0
    assert gd["filing_minus_no_filing"]["n_days"] == 0
    assert "insufficient sample" in gd["portfolio_net_all"]["verdict"]


def test_label_counts_unread_filings_and_keeps_the_evidence():
    b = gb.build_board([_pre("A", 90, 100), _pre("C", 108, 100)], VOL)
    f = {"A": [{"category": "Updates", "at": "t", "url": "https://x/a.pdf", "results": False}]}
    gb.label(b, f, {}, {"A": 1, "ZZZ": 4})
    assert b["unread"] == 1 and b["gap_down"][0]["unread"] == 1 and b["gap_up"][0]["unread"] == 0
    assert b["gap_down"][0]["filings"][0]["url"] == "https://x/a.pdf"


class _FakeRedis:
    def __init__(self):
        self.kv, self.h = {}, {}

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, ex=None):
        self.kv[k] = v

    async def hexists(self, k, f):
        return f in self.h

    async def hget(self, k, f):
        return self.h.get(f)

    async def hset(self, k, f, v):
        self.h[f] = v


def _io(monkeypatch, labels):
    """gap_board_io with a fake store, a 2020 board and a scripted news service."""
    import json
    from datetime import date, timedelta

    from app import gap_board_io as gio
    rc = _FakeRedis()
    day = date.today() - timedelta(days=1)
    b = gb.build_board([_pre("A", 90, 100), _pre("B", 95, 100)], VOL)
    b["eligible_symbols"] += [f"F{i}" for i in range(60)]
    gb.label(b, {}, {})
    b.update(day=str(day), prev_session=str(day - timedelta(days=1)), labels_to="09:15")
    rc.kv[gio._BOARD_KEY.format(d=day)] = rc.kv[gio._LATEST_KEY] = json.dumps(b)

    async def redis():
        return rc

    async def fake_labels(*a):
        return labels

    async def bhav(d):
        return _bhav()

    async def no_prices(d, syms, hhmm=None):
        return {}

    monkeypatch.setattr(gio, "_get_redis", redis)
    monkeypatch.setattr(gio, "_labels", fake_labels)
    monkeypatch.setattr(gio, "entry_prices", no_prices)
    monkeypatch.setattr(gio, "bhavcopy", bhav)
    return gio, rc, str(day)


def test_a_board_without_labels_is_not_graded_as_no_filing(monkeypatch):
    import asyncio
    gio, rc, day = _io(monkeypatch, ({}, {}, {}, False))
    assert asyncio.run(gio.grade_pending(2)) == {"graded": []}
    assert rc.h == {}


def test_grading_fetches_missing_labels_first(monkeypatch):
    import asyncio
    import json
    gio, rc, day = _io(monkeypatch, ({"A": [{"category": "x", "at": "t"}]}, {}, {}, True))
    assert asyncio.run(gio.grade_pending(2)) == {"graded": [day]}
    g = json.loads(rc.h[day])
    assert next(r for r in g["gap_down"] if r["symbol"] == "A")["has_filing"] is True
    assert json.loads(rc.kv[gio._LATEST_KEY])["labelled"] is True


# ── 09:20 entry (2026-12-18) ─────────────────────────────────────────────────
# The official open is an auction print; the first realistic fill is the 09:20
# bar. Grades carry both, and the 09:20 one is what a tradeable rule must clear.

def test_grade_adds_the_0920_return_where_a_price_exists():
    b = gb.build_board([_pre("A", 90, 100), _pre("B", 95, 100), _pre("C", 108, 100)], VOL)
    b["eligible_symbols"] += [f"F{i}" for i in range(60)]
    gb.label(b, {}, {})
    g = gb.grade_day(b, _bhav(), {"A": 91.8})
    a = next(r for r in g["gap_down"] if r["symbol"] == "A")
    assert a["entry_920"] == 91.8 and a["o2c_920"] == 1.111     # 92.82 / 91.8 - 1
    assert a["o2c"] == 2.0, "the official-open return is unchanged"
    assert all("o2c_920" not in r for r in g["gap_down"] if r["symbol"] != "A")
    assert g["entry_920_n"] == 1


def test_aggregate_0920_counts_only_days_with_0920_prices():
    priced = {"gap_down": [{"o2c": 2.0, "o2c_920": 1.0, "lift": 1, "has_filing": False},
                           {"o2c": 0.0, "o2c_920": -1.0, "lift": 0, "has_filing": True}],
              "gap_up": [], "fidelity": {"gap_down": 10, "gap_up": 10}}
    unpriced = {"gap_down": [{"o2c": 5.0, "lift": 4, "has_filing": False}],
                "gap_up": [], "fidelity": {"gap_down": 10, "gap_up": 10}}
    gd = gb.aggregate([priced, unpriced])["gap_down"]
    assert gd["portfolio_net_all"]["n_days"] == 2
    assert gd["portfolio_net_all_920"]["n_days"] == 1
    assert gd["portfolio_net_no_filing_920"]["mean_lift"] == round(1.0 - gb.COST_PCT, 4)
    assert gd["filing_minus_no_filing_920"]["mean_lift"] == -2.0


def test_bar_open_at_picks_the_0920_bar_in_ist():
    from datetime import date, datetime, time
    from app import gap_board_io as gio
    d = date(2026, 12, 17)
    t915 = int(datetime.combine(d, time(9, 15), gio.IST).timestamp())
    chart = {"chart": {"result": [{"timestamp": [t915, t915 + 300, t915 + 600],
             "indicators": {"quote": [{"open": [185.77, 187.28, 188.23]}]}}]}}
    assert gio.bar_open_at(chart, d, "09:20") == 187.28
    assert gio.bar_open_at(chart, d, "09:35") is None
    assert gio.bar_open_at({"chart": {"result": []}}, d, "09:20") is None


def test_a_day_graded_without_0920_prices_is_regraded_with_them(monkeypatch):
    import asyncio
    import json
    gio, rc, day = _io(monkeypatch, ({}, {}, {}, True))
    rc.h[day] = json.dumps({"day": day, "gap_down": [], "gap_up": []})   # an old-style grade

    async def prices(d, syms, hhmm=None):
        assert set(syms) == {"A", "B"}
        return {"A": 92.0}

    monkeypatch.setattr(gio, "entry_prices", prices)
    assert asyncio.run(gio.grade_pending(2)) == {"graded": [day]}
    g = json.loads(rc.h[day])
    assert g["entry_920_n"] == 1
    assert asyncio.run(gio.grade_pending(2)) == {"graded": []}, "a priced grade is not redone"
