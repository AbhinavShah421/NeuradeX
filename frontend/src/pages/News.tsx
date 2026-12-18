/**
 * News — market news and exchange filings, newest first.
 *
 * Three things this page has to keep straight, because getting them wrong
 * would mislead someone looking at it with money in mind:
 *
 *   • The labels (good/bad, importance) are a small model's reading, not a
 *     fact. They are marked as AI-read, and the headline always links to the
 *     original.
 *   • Collecting and reading are separate. If the reader is down, news still
 *     arrives and is shown unread, so an outage never looks like a quiet day.
 *   • Nothing here trades. Paper trading does not read this feed.
 *
 * Response keys arrive camelCased by the app-wide axios interceptor.
 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import axios from 'axios';
import apiService from '../services/api';
import { NewsDirection, NewsFeed, NewsItem, NewsView } from '../types';

const POLL_MS = 20_000;
const FRESH_MS = 120_000;   // how long a story that just arrived stays marked

const VIEWS: { key: NewsView; label: string; hint: string }[] = [
  { key: 'important', label: 'Important',  hint: 'Company news rated 3 or higher out of 5. Price recaps and routine filings are left out.' },
  { key: 'news',      label: 'News',       hint: 'Stories from the news sites, including ones that name no listed company.' },
  { key: 'filings',   label: 'NSE filings', hint: 'Official company announcements to the exchange. Routine notices are left out.' },
  { key: 'deals',     label: 'Bulk deals', hint: 'Large bulk and block deals published by NSE after the close.' },
];

const HOURS = [{ v: 6, label: '6h' }, { v: 24, label: '24h' }, { v: 72, label: '3d' }, { v: 168, label: '7d' }];

const DIRECTIONS: Record<NewsDirection, { label: string; mark: string; color: string }> = {
  positive: { label: 'Good',    mark: '▲', color: 'var(--nd-green)' },
  negative: { label: 'Bad',     mark: '▼', color: 'var(--nd-red)' },
  mixed:    { label: 'Mixed',   mark: '◆', color: 'var(--nd-orange)' },
  neutral:  { label: 'Neutral', mark: '●', color: 'var(--nd-text-2)' },
};

const SOURCES: Record<string, string> = {
  nse_ann: 'NSE filing', nse_deals: 'NSE deals', gnews_nse: 'Google News',
  et_stocks: 'Economic Times', et_markets: 'Economic Times', et_earnings: 'Economic Times',
  mc_business: 'Moneycontrol', mc_markets: 'Moneycontrol', mc_results: 'Moneycontrol', mc_buzz: 'Moneycontrol',
  mint_markets: 'Mint', mint_companies: 'Mint',
  bs_markets: 'Business Standard', bs_companies: 'Business Standard',
  hbl_stocks: 'BusinessLine', hbl_companies: 'BusinessLine', ndtv_profit: 'NDTV Profit',
};

const EVENTS: Record<string, string> = {
  earnings: 'Results', guidance: 'Guidance', order_win: 'Order win', m_and_a: 'Deal / merger',
  fundraise: 'Fundraise', dividend_buyback: 'Dividend / buyback', rating_change: 'Rating change',
  analyst_view: 'Analyst view', management_change: 'Management', regulatory_action: 'Regulator',
  legal: 'Legal', insider_pledge: 'Promoter / pledge', block_bulk_deal: 'Bulk deal',
  capacity_expansion: 'Expansion', product_launch: 'Launch', operational_disruption: 'Disruption',
  sector_macro: 'Sector / economy', price_recap: 'Price recap', routine: 'Routine',
};

const IST = 'Asia/Kolkata';
const clock = (iso: string) =>
  new Date(iso).toLocaleTimeString('en-IN', { timeZone: IST, hour: '2-digit', minute: '2-digit', hour12: false });
const dayOf = (iso: string) =>
  new Date(iso).toLocaleDateString('en-IN', { timeZone: IST, day: 'numeric', month: 'short' });

function ago(iso: string | null | undefined, now: number): string {
  if (!iso) return 'not yet';
  const s = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000));
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

/** Feeds are outside content: only ever link to a real web address. */
const safeUrl = (u?: string | null) => (u && /^https?:\/\//i.test(u) ? u : undefined);

const squash = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();

/** The extra line under the headline, only when it adds something to it. */
function detail(it: NewsItem): string | null {
  const text = (it.status === 'done' ? it.factSummary : it.nseText) || '';
  const a = squash(text), b = squash(it.title);
  return !a || b.includes(a) || a.startsWith(b) ? null : text;
}

const Importance: React.FC<{ level: number }> = ({ level }) => (
  <span className="nd-news-imp" role="img" aria-label={`Importance ${level} of 5`} title={`Importance ${level} of 5 (AI-read)`}>
    {[1, 2, 3, 4, 5].map(n => <i key={n} className={n <= level ? 'on' : ''} />)}
  </span>
);

const Row: React.FC<{ it: NewsItem; now: number; fresh: boolean }> = ({ it, now, fresh }) => {
  const url = safeUrl(it.url) || safeUrl(it.attachmentUrl);
  // The model marks these as not being about a listed company, so any ticker
  // attached to one is a weak name match ("NSE shares" is not a stock).
  const companies = it.status === 'irrelevant' ? [] : it.companies;
  const top = companies.reduce((m, c) => Math.max(m, c.materiality || 0), 0);
  const unread = it.status === 'pending';
  const aiRead = (it.method || '').startsWith('llm');
  const outlets = Array.from(new Set((it.sources?.length ? it.sources : [it.source]).map(s => SOURCES[s] || s)));
  const extra = detail(it);

  return (
    <li className={`nd-news-row${fresh ? ' is-fresh' : ''}`}>
      <div className="nd-news-time" title={`Published ${it.publishedAt ? `${dayOf(it.publishedAt)} ${clock(it.publishedAt)}` : 'time unknown'}, seen by NeuradeX ${clock(it.firstSeenAt)} IST`}>
        <b>{clock(it.at)}</b>
        <span>{ago(it.at, now)}</span>
      </div>
      <div className="nd-news-body">
        <div className="nd-news-title">
          {url ? <a href={url} target="_blank" rel="noopener noreferrer">{it.title}</a> : it.title}
        </div>
        {extra && <p className="nd-news-detail">{extra}</p>}
        <div className="nd-news-meta">
          {companies.slice(0, 6).map(c => {
            const d = DIRECTIONS[c.direction || 'neutral'] || DIRECTIONS.neutral;
            return (
              <Link key={c.symbol} to={`/stocks/${encodeURIComponent(c.symbol)}`} className="nd-news-co" style={{ color: d.color }}>
                <span aria-hidden="true">{d.mark}</span> {c.symbol} <span className="nd-news-dir">{d.label}</span>
              </Link>
            );
          })}
          {companies.length > 6 && <span>+{companies.length - 6} more</span>}
          {it.eventType && EVENTS[it.eventType] && <span className="nd-chip-tag">{EVENTS[it.eventType]}</span>}
          <span>{outlets.slice(0, 3).join(', ')}{outlets.length > 3 ? ` +${outlets.length - 3}` : ''}</span>
          {unread && <span style={{ color: 'var(--nd-orange)' }}>Waiting to be read</span>}
          {aiRead && it.confidence === 'low' && <span>AI unsure</span>}
        </div>
      </div>
      {top > 0 && aiRead && <Importance level={top} />}
    </li>
  );
};

const News: React.FC = () => {
  const [view, setView] = useState<NewsView>('important');
  const [hours, setHours] = useState(24);
  const [direction, setDirection] = useState<'' | NewsDirection>('');
  const [search, setSearch] = useState('');
  const [q, setQ] = useState('');
  const [feed, setFeed] = useState<NewsFeed | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [now, setNow] = useState(Date.now());
  const seen = useRef<Map<number, number>>(new Map());

  useEffect(() => {
    const t = setTimeout(() => setQ(search.trim()), 350);
    return () => clearTimeout(t);
  }, [search]);

  useEffect(() => {
    const ctl = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let first = true;
    seen.current = new Map();
    setLoading(true);

    const load = async () => {
      // A hidden tab keeps its timer but skips the request.
      if (first || !document.hidden) {
        try {
          const r = await apiService.newsFeed(
            { view, hours, direction: direction || undefined, q: q || undefined, limit: 150 }, ctl.signal);
          if (ctl.signal.aborted) return;
          const data = r.data;
          if (!data) throw new Error('empty response');
          const t = Date.now();
          data.items.forEach(i => {
            // Everything on the first load is old news; only later arrivals are "new".
            if (!seen.current.has(i.id)) seen.current.set(i.id, first ? 0 : t);
          });
          setFeed(data); setError(null); first = false;
        } catch (e) {
          if (ctl.signal.aborted || axios.isCancel(e)) return;
          setError('Could not load the news. Trying again automatically.');
        }
        setLoading(false); setNow(Date.now());
      }
      timer = setTimeout(load, POLL_MS);
    };
    load();
    return () => { ctl.abort(); if (timer) clearTimeout(timer); };
  }, [view, hours, direction, q]);

  const days = useMemo(() => {
    const out: { day: string; items: NewsItem[] }[] = [];
    (feed?.items || []).forEach(i => {
      const day = dayOf(i.at);
      if (out[out.length - 1]?.day !== day) out.push({ day, items: [] });
      out[out.length - 1].items.push(i);
    });
    return out;
  }, [feed]);

  const counts = feed?.counts;
  const nseStale = feed?.nseCheckedAt
    ? now - new Date(feed.nseCheckedAt).getTime() > (feed.nseIntervalS * 3 + 60) * 1000 : false;
  const filtered = Boolean(q || direction);
  const current = VIEWS.find(v => v.key === view)!;

  return (
    <div style={{ maxWidth: 1080, margin: '0 auto' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        <h1 className="nd-page-title" style={{ margin: 0 }}>Market news</h1>
        {feed && !error && !nseStale && <span className="nd-lamp" aria-hidden="true" />}
        <span className="nd-live-note">
          {feed ? `NSE checked ${ago(feed.nseCheckedAt, now)}, news sites ${ago(feed.rssCheckedAt, now)}` : 'Connecting'}
        </span>
      </div>
      <p className="nd-page-sub" style={{ margin: '6px 0 16px' }}>
        Good/bad and importance are read by AI and can be wrong, so open the original before relying on one.
        Paper trading does not use this feed.
      </p>

      {error && <div className="nd-news-alert" role="alert">{error}</div>}
      {feed && nseStale && (
        <div className="nd-news-alert" role="status">
          NSE has not answered since {clock(feed.nseCheckedAt!)}, so new filings may be missing.
        </div>
      )}
      {feed && !feed.reader && (
        <div className="nd-news-alert" role="status">
          The AI reader is not available right now. News still arrives, but new stories are not labelled until it is back.
        </div>
      )}

      <div className="nd-tabs is-wide" role="tablist" aria-label="Kind of news" style={{ marginBottom: 12 }}>
        {VIEWS.map(v => (
          <button key={v.key} role="tab" aria-selected={view === v.key} onClick={() => setView(v.key)}>
            {v.label}{counts ? ` ${counts[v.key]}` : ''}
          </button>
        ))}
      </div>

      <div className="nd-news-filters">
        <input className="nd-input" type="search" value={search} maxLength={80}
               onChange={e => setSearch(e.target.value)} placeholder="Search headlines" aria-label="Search headlines" />
        <div className="nd-seg" role="group" aria-label="Good or bad news" style={{ ['--fader' as any]: 'var(--nd-accent)' }}>
          {([['', 'All'], ['positive', 'Good'], ['negative', 'Bad']] as const).map(([v, label]) => (
            <button key={label} aria-pressed={direction === v} onClick={() => setDirection(v)}>{label}</button>
          ))}
        </div>
        <div className="nd-seg" role="group" aria-label="How far back" style={{ ['--fader' as any]: 'var(--nd-accent)' }}>
          {HOURS.map(h => (
            <button key={h.v} aria-pressed={hours === h.v} onClick={() => setHours(h.v)}>{h.label}</button>
          ))}
        </div>
        {counts && counts.waiting > 0 && (
          <span className="nd-live-note" style={{ marginLeft: 'auto' }}>{counts.waiting} waiting to be read</span>
        )}
      </div>
      <p style={{ fontSize: 12.5, color: 'var(--nd-text-2)', margin: '0 0 12px' }}>{current.hint}</p>

      <div className="nd-card" style={{ padding: 0, opacity: loading && feed ? 0.6 : 1 }} aria-busy={loading}>
        {!feed && loading && <div className="nd-news-empty">Loading news…</div>}
        {feed && !feed.items.length && (
          <div className="nd-news-empty">
            {filtered ? 'Nothing matches these filters.' : `Nothing here in the last ${HOURS.find(h => h.v === hours)!.label}.`}
            {view === 'important' && !filtered && ' Try the News or NSE filings tab.'}
          </div>
        )}
        {days.map(d => (
          <section key={d.day}>
            <h2 className="nd-news-day">{d.day}</h2>
            <ul className="nd-news-list">
              {d.items.map(i => (
                <Row key={i.id} it={i} now={now} fresh={now - (seen.current.get(i.id) || 0) < FRESH_MS} />
              ))}
            </ul>
          </section>
        ))}
      </div>
      {feed && feed.items.length >= 150 && (
        <p className="nd-live-note" style={{ marginTop: 10 }}>Showing the newest 150. Search or shorten the time range to narrow it down.</p>
      )}
    </div>
  );
};

export default News;
