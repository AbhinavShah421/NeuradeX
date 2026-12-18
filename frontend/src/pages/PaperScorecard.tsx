/**
 * Paper Scorecard — paper trading's results one trading day at a time, with
 * an across-days verdict that refuses to call anything before 20 days.
 *
 *   • A day is one observation. Trades on the same day share that day's
 *     market, so a trade win rate or a short run of good days says little.
 *   • The headline is the paper sessions' own book, after charges.
 *   • The executor's copies are compared on the SAME stocks, by price move,
 *     because the executor records no charges and sizes trades differently.
 *
 * Response keys arrive camelCased by the app-wide axios interceptor.
 */
import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import axios from 'axios';
import apiService from '../services/api';
import { DayStat, PaperDay, PaperScorecard as Card } from '../types';

const POLL_MS = 60_000;
const IST = 'Asia/Kolkata';
const WINDOWS = [30, 90, 180, 365];

const signed = (n: number | null | undefined, d = 2, unit = '%') =>
  n == null ? '–' : `${n > 0 ? '+' : n < 0 ? '−' : ''}${Math.abs(n).toFixed(d)}${unit}`;
const rupees = (n: number | null | undefined) =>
  n == null ? '–' : `${n > 0 ? '+' : n < 0 ? '−' : ''}₹${Math.abs(Math.round(n)).toLocaleString('en-IN')}`;
const tone = (n: number | null | undefined) =>
  n == null || n === 0 ? 'var(--nd-text-2)' : n > 0 ? 'var(--nd-green)' : 'var(--nd-red)';
const dayLabel = (d: string) =>
  new Date(`${d}T12:00:00+05:30`).toLocaleDateString('en-IN', { timeZone: IST, weekday: 'short', day: 'numeric', month: 'short' });
const tText = (s?: DayStat) => (s?.t == null ? '' : `t ${s.t > 0 ? '+' : s.t < 0 ? '−' : ''}${Math.abs(s.t).toFixed(2)}`);

const REASONS: Record<string, string> = {
  target: 'Hit the target',
  trail_lock: 'Trailing stop, gain locked',
  stop: 'Stop loss',
  hold_review_stagnant: 'Stalled, closed at the 60-min review',
  ensemble_sell: 'AI sell signal',
  drop_pattern: 'Drop pattern',
  session_end: 'Session end',
  take_profit: 'Take profit',
  stop_loss: 'Stop loss',
  square_off: '14:45 square-off',
  unknown: 'Not recorded',
};
const reason = (r: string | null) => REASONS[r || 'unknown'] || (r || '').replace(/_/g, ' ');

const Metric: React.FC<{ label: string; value: string; sub: string; t?: number | null }> = ({ label, value, sub, t }) => (
  <div className="nd-metric" style={{ ['--tone' as any]: tone(t) }}>
    <div className="nd-metric-label">{label}</div>
    <div className="nd-metric-value">{value}</div>
    <div className="nd-metric-sub">{sub}</div>
  </div>
);

/** The plain-language verdict, with the sample size first. */
const Verdict: React.FC<{ c: Card }> = ({ c }) => {
  const s = c.summary;
  const pt = s.perTradeNet;
  const min = s.minDays;
  const strong = pt.t != null && Math.abs(pt.t) >= s.tEstablished;
  let text: string;
  if (s.nDays === 0) {
    text = 'No finished paper-trading days in this window yet. A day is added once trading ends at 15:30.';
  } else if (s.nDays < min) {
    text = `${s.nDays} of ${min} days. On an average day so far, paper trading ${(pt.mean ?? 0) < 0 ? 'lost' : 'made'} `
      + `${signed(Math.abs(pt.mean ?? 0))} per trade after charges${pt.t != null ? ` (${tText(pt)})` : ''}. `
      + `That is too few days for a verdict.`
      + (strong ? ` The days are consistent enough that, if the next ${min - s.nDays} look the same, this will count as established.` : '');
  } else if (pt.verdict === 'established negative') {
    text = `Paper trading loses money: ${signed(pt.mean)} per trade after charges on an average day, over ${s.nDays} days (${tText(pt)}).`;
  } else if (pt.verdict === 'established positive') {
    text = `Paper trading makes money: ${signed(pt.mean)} per trade after charges on an average day, over ${s.nDays} days (${tText(pt)}).`;
  } else {
    text = `No measurable edge either way over ${s.nDays} days: ${signed(pt.mean)} per trade after charges (${tText(pt)}). `
      + `A result counts only beyond t ±${s.tEstablished}.`;
  }
  const pct = Math.min(100, (s.nDays / min) * 100);
  return (
    <section className="nd-card" style={{ padding: '14px 16px 16px', marginBottom: 16 }}>
      <h2 style={{ fontSize: 15, fontWeight: 600, margin: 0, color: 'var(--nd-text-1)' }}>Verdict</h2>
      <p style={{ margin: '6px 0 10px', fontSize: 14, lineHeight: 1.55, color: 'var(--nd-text-1)', maxWidth: 820 }}>{text}</p>
      <div role="progressbar" aria-label="Days counted toward a verdict" aria-valuemin={0} aria-valuemax={min} aria-valuenow={Math.min(s.nDays, min)}
           style={{ height: 6, borderRadius: 3, background: 'var(--nd-border, rgba(127,127,127,.25))', maxWidth: 420, overflow: 'hidden' }}>
        <div style={{ width: `${pct}%`, height: '100%', background: s.nDays >= min ? 'var(--nd-green)' : 'var(--nd-orange)' }} />
      </div>
      <div className="nd-gap-dim" style={{ fontSize: 12, marginTop: 4 }}>
        {Math.min(s.nDays, min)} of {min} days needed before any verdict
      </div>
    </section>
  );
};

const DayTrades: React.FC<{ d: PaperDay }> = ({ d }) => (
  <tr>
    <td colSpan={8} style={{ padding: '4px 8px 12px' }}>
      <table className="nd-table nd-gap-table" style={{ fontSize: 12.5 }}>
        <thead><tr>
          <th scope="col" style={{ textAlign: 'left' }}>Book</th>
          <th scope="col" style={{ textAlign: 'left' }}>Stock</th>
          <th scope="col" style={{ textAlign: 'right' }}>In → out</th>
          <th scope="col" style={{ textAlign: 'right' }}>Price in → out</th>
          <th scope="col" style={{ textAlign: 'right' }}>Result</th>
          <th scope="col" style={{ textAlign: 'right' }}>₹</th>
          <th scope="col" style={{ textAlign: 'left' }}>Why it closed</th>
        </tr></thead>
        <tbody>
          {d.trades.map((t, i) => (
            <tr key={i} style={t.book === 'executor' ? { opacity: 0.72 } : undefined}>
              <td>{t.book === 'session' ? 'Paper session' : 'Executor copy'}</td>
              <td><Link to={`/stocks/${encodeURIComponent(t.symbol)}`} className="nd-gap-sym">{t.symbol}</Link></td>
              <td className="num">{t.opened} → {t.closed ?? 'open'}</td>
              <td className="num">
                {t.entryPrice != null ? t.entryPrice.toFixed(2) : '–'} → {t.exitPrice != null ? t.exitPrice.toFixed(2) : '–'}
              </td>
              <td className="num" style={{ color: tone(t.pnlPct) }}>{signed(t.pnlPct)}</td>
              <td className="num" style={{ color: tone(t.pnlAbs) }}>{rupees(t.pnlAbs)}</td>
              <td>{t.closed ? reason(t.exitReason) : <span className="nd-gap-dim">Still open</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="nd-gap-dim" style={{ fontSize: 12, marginTop: 4 }}>
        Paper-session results are after charges. Executor results are the price move only, on a smaller position.
      </div>
    </td>
  </tr>
);

const PaperScorecard: React.FC = () => {
  const [days, setDays] = useState(90);
  const [card, setCard] = useState<Card | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<Set<string>>(new Set());

  useEffect(() => {
    const ctl = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let first = true;
    const load = async () => {
      if (first || !document.hidden) {
        try {
          const r = await apiService.paperScorecard(days, ctl.signal);
          if (ctl.signal.aborted) return;
          if (!r.data) throw new Error('empty response');
          setCard(r.data); setError(null); first = false;
        } catch (e) {
          if (ctl.signal.aborted || axios.isCancel(e)) return;
          setError('Could not load the scorecard. Trying again automatically.');
        }
      }
      timer = setTimeout(load, POLL_MS);
    };
    load();
    return () => { ctl.abort(); if (timer) clearTimeout(timer); };
  }, [days]);

  const toggle = (d: string) => setOpen(prev => {
    const next = new Set(prev);
    if (next.has(d)) next.delete(d); else next.add(d);
    return next;
  });

  const s = card?.summary;
  return (
    <div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        <h1 className="nd-page-title" style={{ margin: 0 }}>Paper scorecard</h1>
        <select className="nd-select" style={{ width: 'auto' }} value={days} onChange={e => setDays(Number(e.target.value))} aria-label="Window">
          {WINDOWS.map(w => <option key={w} value={w}>Last {w} days</option>)}
        </select>
      </div>
      <p style={{ margin: '6px 0 14px', fontSize: 13.5, lineHeight: 1.55, color: 'var(--nd-text-2)', maxWidth: 820 }}>
        Paper trading's results, one trading day at a time. Each day counts once, however many trades it had, because
        trades on the same day ride the same market. Nothing is called a result until there are {s?.minDays ?? 20} days.
      </p>

      {error && <div className="nd-news-alert" role="alert">{error}</div>}
      {!card && !error && <div className="nd-news-empty">Loading the scorecard…</div>}

      {card && s && (
        <>
          <Verdict c={card} />

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: 12, marginBottom: 16 }}>
            <Metric label="Per trade, after charges" value={signed(s.perTradeNet.mean)}
                    sub={s.nDays ? `average day · ${tText(s.perTradeNet) || 'one day'}` : 'no days yet'} t={s.perTradeNet.mean} />
            <Metric label="Rupees per day" value={rupees(s.rupeesPerDay.mean)}
                    sub={s.nDays ? `${rupees(s.pnlAbs)} over ${s.nDays} days` : 'no days yet'} t={s.rupeesPerDay.mean} />
            <Metric label="Days that made money" value={s.nDays ? `${s.daysPositive} of ${s.nDays}` : '–'}
                    sub={s.trades ? `${s.wins} of ${s.trades} trades won (${Math.round((100 * s.wins) / s.trades)}%)` : 'no trades yet'}
                    t={s.nDays ? s.daysPositive / s.nDays - 0.5 : null} />
            <Metric label="Session exits vs executor's" value={signed(s.sessionMinusExecutorExits.mean, 2, ' pts')}
                    sub={s.exitPairs ? `${s.exitPairs} same-stock pairs, ${s.sessionMinusExecutorExits.nDays} days · ${tText(s.sessionMinusExecutorExits) || 'one day'}` : 'no copied trades yet'}
                    t={s.sessionMinusExecutorExits.mean} />
          </div>

          <section className="nd-card" style={{ padding: '14px 16px 16px', marginBottom: 16 }}>
            <h2 style={{ fontSize: 15, fontWeight: 600, margin: 0, color: 'var(--nd-text-1)' }}>Day by day</h2>
            <p style={{ margin: '4px 0 10px', fontSize: 13, lineHeight: 1.5, color: 'var(--nd-text-2)' }}>
              Click a day to see its trades. "Exits vs executor" compares the same stocks in both books by price move: above zero
              means the paper session's exit did better than the executor's own stop and target.
              {!card.niftyAvailable && ' Nifty figures are unavailable right now.'}
            </p>
            {card.days.length === 0
              ? <div className="nd-news-empty">No paper trades in this window.</div>
              : (
                <div className="nd-table-wrap">
                  <table className="nd-table nd-gap-table">
                    <thead><tr>
                      <th scope="col" style={{ textAlign: 'left' }}>Day</th>
                      <th scope="col" style={{ textAlign: 'right' }}>Trades</th>
                      <th scope="col" style={{ textAlign: 'right' }}>Won</th>
                      <th scope="col" style={{ textAlign: 'right' }}>Net ₹</th>
                      <th scope="col" style={{ textAlign: 'right' }}>Per trade, after charges</th>
                      <th scope="col" style={{ textAlign: 'right' }}>Nifty 50, open to close</th>
                      <th scope="col" style={{ textAlign: 'right' }}>Exits vs executor</th>
                      <th scope="col" style={{ textAlign: 'left' }} />
                    </tr></thead>
                    <tbody>
                      {[...card.days].reverse().map(d => (
                        <React.Fragment key={d.day}>
                          <tr>
                            <td>
                              <button className="nd-gap-daybtn" onClick={() => toggle(d.day)} aria-expanded={open.has(d.day)}>
                                {open.has(d.day) ? '▾' : '▸'} {dayLabel(d.day)}
                              </button>
                            </td>
                            <td className="num">{d.session.n}{d.session.open > 0 && <span className="nd-gap-dim"> +{d.session.open} open</span>}</td>
                            <td className="num">{d.session.n ? d.session.wins : '–'}</td>
                            <td className="num" style={{ color: tone(d.session.pnlAbs) }}>{d.session.n ? rupees(d.session.pnlAbs) : '–'}</td>
                            <td className="num" style={{ color: tone(d.session.avgPct), fontWeight: 600 }}>{signed(d.session.avgPct)}</td>
                            <td className="num" style={{ color: tone(d.niftyO2c) }}>{signed(d.niftyO2c)}</td>
                            <td className="num" style={{ color: tone(d.exitGap) }}>
                              {d.exitPairs ? <>{signed(d.exitGap, 2, ' pts')}<span className="nd-gap-dim"> · {d.exitPairs}</span></> : '–'}
                            </td>
                            <td>{!d.final && <span className="nd-chip-tag" style={{ color: 'var(--nd-orange)' }}>In progress</span>}</td>
                          </tr>
                          {open.has(d.day) && <DayTrades d={d} />}
                        </React.Fragment>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            {s.skippedNonTradingDays.length > 0 && (
              <div className="nd-gap-dim" style={{ fontSize: 12, marginTop: 8 }}>
                Left out: {s.skippedNonTradingDays.map(dayLabel).join(', ')}. The market was closed, so those sessions replayed an earlier day.
              </div>
            )}
            <div className="nd-gap-dim" style={{ fontSize: 12, marginTop: 4 }}>
              Days when paper trading made no trades, or was switched off, do not appear and do not count.
              Today counts once trading ends at 15:30.
            </div>
          </section>

          {s.byExitReason.length > 0 && (
            <section className="nd-card" style={{ padding: '14px 16px 16px' }}>
              <h2 style={{ fontSize: 15, fontWeight: 600, margin: 0, color: 'var(--nd-text-1)' }}>How trades closed</h2>
              <p style={{ margin: '4px 0 10px', fontSize: 13, lineHeight: 1.5, color: 'var(--nd-text-2)' }}>
                Paper-session trades on finished days, after charges. This shows where money is lost, not why: an exit that looks bad
                usually follows an entry that was already going wrong.
              </p>
              <div className="nd-table-wrap">
                <table className="nd-table nd-gap-table">
                  <thead><tr>
                    <th scope="col" style={{ textAlign: 'left' }}>Closed by</th>
                    <th scope="col" style={{ textAlign: 'right' }}>Trades</th>
                    <th scope="col" style={{ textAlign: 'right' }}>Won</th>
                    <th scope="col" style={{ textAlign: 'right' }}>Average</th>
                    <th scope="col" style={{ textAlign: 'right' }}>Net ₹</th>
                  </tr></thead>
                  <tbody>
                    {s.byExitReason.map(r => (
                      <tr key={r.reason}>
                        <td>{reason(r.reason)}</td>
                        <td className="num">{r.n}</td>
                        <td className="num">{r.wins}</td>
                        <td className="num" style={{ color: tone(r.avgPct) }}>{signed(r.avgPct)}</td>
                        <td className="num" style={{ color: tone(r.pnlAbs) }}>{rupees(r.pnlAbs)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}
        </>
      )}
    </div>
  );
};

export default PaperScorecard;
