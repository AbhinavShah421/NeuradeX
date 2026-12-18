/**
 * Gap Board — the scanner's shadow list of the day's biggest opening gaps,
 * laid out so a person can check its work.
 *
 *   • Every claim carries its evidence: the two prices behind a gap, the
 *     filing with its exchange timestamp and a link to the original, and a
 *     link to NSE's own quote page.
 *   • A stock appears only once the AI has read its filings. Until then it is
 *     counted as waiting, never shown as if there were nothing to read.
 *   • Nothing is bought from this list, and the track record makes no claim
 *     until it covers enough days.
 *
 * Response keys arrive camelCased by the app-wide axios interceptor.
 */
import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import axios from 'axios';
import apiService from '../services/api';
import { GapBoardData, GapBucket, GapDay, GapEntry, GapStat } from '../types';

const POLL_MS = 30_000;
const MIN_DAYS = 20;

const BUCKETS: { key: GapBucket; title: string; past: string }[] = [
  { key: 'gapDown', title: 'Opened lower',
    past: 'In 608 past sessions, stocks like these with no filing rose 0.91% on average from open to close. With a filing they barely moved (+0.02%).' },
  { key: 'gapUp', title: 'Opened higher',
    past: 'In 608 past sessions, stocks like these with no filing fell 1.49% on average from open to close. With a filing they fell less (−0.67%).' },
];

const IST = 'Asia/Kolkata';
const price = (n: number) => `₹${n.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const signed = (n: number | null | undefined, d = 2) =>
  n == null ? '–' : `${n > 0 ? '+' : n < 0 ? '−' : ''}${Math.abs(n).toFixed(d)}%`;
const tone = (n: number | null | undefined) =>
  n == null || n === 0 ? 'var(--nd-text-2)' : n > 0 ? 'var(--nd-green)' : 'var(--nd-red)';
const when = (iso?: string | null) => iso
  ? new Date(iso).toLocaleString('en-IN', { timeZone: IST, day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false })
  : '';
const dayLabel = (d: string) =>
  new Date(`${d}T12:00:00+05:30`).toLocaleDateString('en-IN', { timeZone: IST, weekday: 'short', day: 'numeric', month: 'short' });
const today = () => new Date().toLocaleDateString('en-CA', { timeZone: IST });
const safeUrl = (u?: string | null) => (u && /^https?:\/\//i.test(u) ? u : undefined);
const mean = (xs: number[]) => (xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null);

const DIR: Record<string, { label: string; color: string }> = {
  positive: { label: '▲ Good', color: 'var(--nd-green)' },
  negative: { label: '▼ Bad', color: 'var(--nd-red)' },
  mixed: { label: '◆ Mixed', color: 'var(--nd-orange)' },
  neutral: { label: '● Neutral', color: 'var(--nd-text-2)' },
};

const Ext: React.FC<{ href?: string; children: React.ReactNode }> = ({ href, children }) =>
  href ? <a className="nd-gap-link" href={href} target="_blank" rel="noopener noreferrer">{children}</a> : <>{children}</>;

const Dir: React.FC<{ d?: string | null }> = ({ d }) => {
  const v = DIR[d || 'neutral'] || DIR.neutral;
  return <span style={{ color: v.color, whiteSpace: 'nowrap' }}>{v.label}</span>;
};

const Evidence: React.FC<{ e: GapEntry }> = ({ e }) => {
  // Filings carry the AI's reading themselves, so they are not repeated as news.
  const press = e.news.filter(n => (n.method || '').startsWith('llm') && n.source !== 'nse_ann');
  const deal = e.news.find(n => n.eventType === 'block_bulk_deal');
  return (
    <div className="nd-gap-why">
      {e.filings.map((f, i) => (
        <div key={i}>
          <span className="nd-chip-tag" style={{ color: 'var(--nd-orange)' }}>Filing</span>{' '}
          <Ext href={safeUrl(f.url)}>{f.category || 'NSE announcement'}</Ext>
          <span className="nd-gap-dim"> {when(f.at)}</span>
          {f.summary
            ? <div className="nd-gap-ai"><Dir d={f.direction} /> {f.summary}</div>
            : <div className="nd-gap-dim">The AI could not read this one. Open it to check.</div>}
        </div>
      ))}
      {press.map((n, i) => (
        <div key={`n${i}`}><Dir d={n.direction} /> <Ext href={safeUrl(n.url)}>{n.summary || n.title}</Ext></div>
      ))}
      {!e.hasFiling && !press.length && <div className="nd-gap-dim">No filing before the open</div>}
      {deal && <div className="nd-gap-dim">Bulk deal the day before: {(deal.summary || '').replace(/^bulk deal:\s*/i, '')}</div>}
    </div>
  );
};

const BoardTable: React.FC<{ bucket: typeof BUCKETS[number]; entries: GapEntry[]; graded?: GapDay }> = ({ bucket, entries, graded }) => {
  const ready = entries.filter(e => !e.unread);
  const waiting = entries.filter(e => e.unread);
  return (
    <section className="nd-card" style={{ padding: '14px 16px 16px', marginBottom: 16 }}>
      <h2 style={{ fontSize: 15, fontWeight: 600, margin: 0, color: 'var(--nd-text-1)' }}>{bucket.title}</h2>
      <p style={{ margin: '4px 0 10px', fontSize: 13, lineHeight: 1.5, color: 'var(--nd-text-2)' }}>{bucket.past}</p>
      {waiting.length > 0 && (
        <div className="nd-news-alert" role="status">
          The AI is still reading filings for {waiting.length} {waiting.length === 1 ? 'stock' : 'stocks'} ({waiting.map(e => e.symbol).join(', ')}).
          {' '}{waiting.length === 1 ? 'It appears' : 'They appear'} here when that is done.
        </div>
      )}
      {ready.length === 0 && waiting.length === 0 && <div className="nd-news-empty">No eligible stocks in this group.</div>}
      {ready.length > 0 && (
        <div className="nd-table-wrap">
          <table className="nd-table nd-gap-table">
            <thead>
              <tr>
                <th scope="col" style={{ textAlign: 'left' }}>Stock</th>
                <th scope="col" style={{ textAlign: 'right' }}>Gap</th>
                <th scope="col" style={{ textAlign: 'right' }}>Last close → open</th>
                <th scope="col" style={{ textAlign: 'left' }}>What was known before the open</th>
                <th scope="col" style={{ textAlign: 'right' }}>Open to close</th>
              </tr>
            </thead>
            <tbody>
              {ready.map(e => {
                const r = graded?.[bucket.key].find(x => x.symbol === e.symbol);
                return (
                  <tr key={e.symbol}>
                    <td>
                      <Link to={`/stocks/${encodeURIComponent(e.symbol)}`} className="nd-gap-sym">{e.symbol}</Link>
                      <div><a className="nd-gap-link nd-gap-dim" href={`https://www.nseindia.com/get-quotes/equity?symbol=${encodeURIComponent(e.symbol)}`}
                              target="_blank" rel="noopener noreferrer">Check on NSE</a></div>
                    </td>
                    <td className="num" style={{ color: tone(e.gapPct), fontWeight: 600 }}>{signed(e.gapPct)}</td>
                    <td className="num">
                      {price(e.prevClose)} → {price(e.iep)}
                      {r && Math.abs(r.open - e.iep) >= 0.005 && <div className="nd-gap-dim">official open {price(r.open)}</div>}
                    </td>
                    <td><Evidence e={e} /></td>
                    <td className="num">
                      {r ? (<><span style={{ color: tone(r.o2c), fontWeight: 600 }}>{signed(r.o2c)}</span>
                        <div className="nd-gap-dim">close {price(r.close)}</div>
                        {r.o2c920 !== undefined && r.entry920 !== undefined && (
                          <div className="nd-gap-dim" title={`Bought at the 09:20 price ${price(r.entry920)}, the first price an order can realistically get`}>
                            from 09:20 <span style={{ color: tone(r.o2c920), fontWeight: 600 }}>{signed(r.o2c920)}</span>
                          </div>
                        )}</>) : <span className="nd-gap-dim">After 18:00</span>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
};

const Stat: React.FC<{ label: string; s?: GapStat }> = ({ label, s }) => (
  <div className="nd-metric" style={{ ['--tone' as any]: tone(s?.meanLift) }}>
    <div className="nd-metric-label">{label}</div>
    <div className="nd-metric-value">{signed(s?.meanLift)}</div>
    <div className="nd-metric-sub">{s?.nDays ? `per day, ${Math.round(s.pctDaysPositive ?? 0)}% of days up` : 'no days yet'}</div>
  </div>
);

const TrackRecord: React.FC<{ data: GapBoardData; onPick: (d: string) => void }> = ({ data, onPick }) => {
  const { summary, days } = data.grades;
  const avg = (d: GapDay, b: GapBucket, noFiling = false) =>
    mean(d[b].filter(r => !noFiling || !r.hasFiling).map(r => r.o2c));
  const avg920 = (d: GapDay, b: GapBucket, noFiling = false) => {
    const xs = d[b].filter(r => (!noFiling || !r.hasFiling) && r.o2c920 !== undefined).map(r => r.o2c920 as number);
    return xs.length ? mean(xs) : undefined;
  };
  return (
    <section className="nd-card" style={{ padding: '14px 16px 16px' }}>
      <h2 style={{ fontSize: 15, fontWeight: 600, margin: 0, color: 'var(--nd-text-1)' }}>Track record</h2>
      <p style={{ margin: '4px 0 12px', fontSize: 13, lineHeight: 1.5, color: 'var(--nd-text-2)' }}>
        {summary.nDays === 0
          ? `No days graded yet. Each trading day is scored after 18:00 against NSE's official prices.`
          : summary.nDays < MIN_DAYS
            ? `${summary.nDays} of ${MIN_DAYS} days graded. It is too early to draw a conclusion from these numbers.`
            : `${summary.nDays} days graded.`}
        {' '}Each return is shown two ways: bought at the official 09:15 opening price, and bought at
        the 09:20 price, the first an order can realistically get. Both sell at the close and pay 0.225% in costs.
        Judge the list on the 09:20 figures: on 52 earlier days, most of the opened-higher stocks' move came in the
        first five minutes, before any order could fill.
      </p>
      {summary.nDays > 0 && (
        <>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: 12, marginBottom: 6 }}>
            <Stat label="Opened lower, all 10" s={summary.gapDown?.portfolioNetAll} />
            <Stat label="Opened lower, no filing" s={summary.gapDown?.portfolioNetNoFiling} />
            <Stat label="Opened higher, all 10" s={summary.gapUp?.portfolioNetAll} />
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: 12, marginBottom: 6 }}>
            <Stat label="Opened lower, all 10, from 09:20" s={summary.gapDown?.portfolioNetAll920} />
            <Stat label="Opened lower, no filing, from 09:20" s={summary.gapDown?.portfolioNetNoFiling920} />
            <Stat label="Opened higher, all 10, from 09:20" s={summary.gapUp?.portfolioNetAll920} />
          </div>
          <div className="nd-table-wrap">
            <table className="nd-table nd-gap-table">
              <thead><tr>
                <th scope="col" style={{ textAlign: 'left' }}>Day (before costs)</th>
                <th scope="col" style={{ textAlign: 'right' }}>Opened lower</th>
                <th scope="col" style={{ textAlign: 'right' }}>Lower, no filing</th>
                <th scope="col" style={{ textAlign: 'right' }}>Lower, no filing, from 09:20</th>
                <th scope="col" style={{ textAlign: 'right' }}>Opened higher</th>
                <th scope="col" style={{ textAlign: 'right' }}>All eligible stocks</th>
                <th scope="col" style={{ textAlign: 'right' }}>List matched official open</th>
              </tr></thead>
              <tbody>
                {[...days].reverse().map(d => (
                  <tr key={d.day}>
                    <td><button className="nd-gap-daybtn" onClick={() => onPick(d.day)}>{dayLabel(d.day)}</button></td>
                    {[avg(d, 'gapDown'), avg(d, 'gapDown', true), avg920(d, 'gapDown', true), avg(d, 'gapUp'), d.mktO2c].map((v, i) => (
                      <td key={i} className="num" style={{ color: tone(v) }}>{signed(v)}</td>
                    ))}
                    <td className="num">{d.fidelity.gapDown + d.fidelity.gapUp} of {d.fidelity.of * 2}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
};

const GapBoard: React.FC = () => {
  const [day, setDay] = useState<string>('');
  const [data, setData] = useState<GapBoardData | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const ctl = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let first = true;
    const load = async () => {
      if (first || !document.hidden) {
        try {
          const r = await apiService.gapBoard(day || undefined, ctl.signal);
          if (ctl.signal.aborted) return;
          if (!r.data) throw new Error('empty response');
          setData(r.data); setError(null); first = false;
        } catch (e) {
          if (ctl.signal.aborted || axios.isCancel(e)) return;
          setError('Could not load the gap board. Trying again automatically.');
        }
      }
      timer = setTimeout(load, POLL_MS);
    };
    load();
    return () => { ctl.abort(); if (timer) clearTimeout(timer); };
  }, [day]);

  const board = data?.board;
  const graded = data?.grades.days.find(d => d.day === board?.day);
  const pastDays = Array.from(new Set([...(data?.grades.days.map(d => d.day) || []), ...(day ? [day] : [])])).sort().reverse();

  return (
    <div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        <h1 className="nd-page-title" style={{ margin: 0 }}>Gap board</h1>
        {pastDays.length > 0 && (
          <select className="nd-select" style={{ width: 'auto' }} value={day} onChange={e => setDay(e.target.value)} aria-label="Day to show">
            <option value="">Latest</option>
            {pastDays.map(d => <option key={d} value={d}>{dayLabel(d)}</option>)}
          </select>
        )}
      </div>
      <p style={{ margin: '6px 0 14px', fontSize: 13.5, lineHeight: 1.55, color: 'var(--nd-text-2)', maxWidth: 820 }}>
        The stocks that opened furthest from their last close, found by the scanner before the market opens.
        This is a test list: nothing is bought from it.
      </p>

      {error && <div className="nd-news-alert" role="alert">{error}</div>}
      {!data && !error && <div className="nd-news-empty">Loading the gap board…</div>}
      {data && !board && <div className="nd-news-empty">No gap board {day ? 'was saved for this day' : 'has been built yet'}.</div>}

      {data && board && (
        <>
          {!day && board.day !== today() && (
            <div className="nd-news-alert" role="status">
              This is the board for {dayLabel(board.day)}. Today's is built at 09:15 on trading days.
            </div>
          )}
          {!board.labelled && (
            <div className="nd-news-alert" role="status">
              The news service did not answer when this board was built, so filings are missing. They are added when it is back.
            </div>
          )}
          <p style={{ fontSize: 13, color: 'var(--nd-text-1)', margin: '0 0 6px' }}>
            <b>{dayLabel(board.day)}</b>: {board.eligible} stocks passed the checks, using NSE's pre-open prices from {board.preopenAt}.
            {graded && ` ${graded.fidelity.gapDown + graded.fidelity.gapUp} of these ${graded.fidelity.of * 2} also made the list using official opening prices.`}
          </p>
          <details className="nd-gap-how">
            <summary>How to check this list</summary>
            <ol>
              <li>Open “Check on NSE” and compare the last close and opening price. Gap = opening price ÷ last close − 1.</li>
              <li>Open the filing. Its time should fall between 15:30 on {dayLabel(board.prevSession)} and {board.labelsTo} on {dayLabel(board.day)}.</li>
              <li>Read the filing against the AI's line below it. The good/bad label is the AI's opinion and can be wrong.</li>
              <li>If a stock you expected is missing, check these limits: main-board shares only, price of ₹30 or more, at least 3 lakh shares
                traded a day on average, at least ₹1 lakh traded in the pre-open session, and a gap under 19.5%.</li>
            </ol>
          </details>
          {BUCKETS.map(b => <BoardTable key={b.key} bucket={b} entries={board[b.key]} graded={graded} />)}
        </>
      )}
      {data && <TrackRecord data={data} onPick={d => { setDay(d); window.scrollTo({ top: 0 }); }} />}
    </div>
  );
};

export default GapBoard;
