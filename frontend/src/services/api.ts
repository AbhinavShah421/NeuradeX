import axios, { AxiosInstance } from 'axios';
import { useAuthStore } from '../stores/authStore';
import { GapBoardData, IndexQuotes, PaperScorecard, NewsFeed, Stock, Prediction, Portfolio, ApiResponse, RiskMetrics, StressTestResult, FactorAnalysis, OptimizationResult, OrderRequest, OrderResponse, AIAnalysis, AgentStock, BacktestResult, LiveSignal, LoginRequest, AuthResponse, SignupSendOtpRequest, SignupVerifyOtpRequest, SignupCompleteRequest, MarketGainersData } from '../types';

const API_BASE_URL = import.meta.env.VITE_API_URL || '';

function snakeToCamel(str: string): string {
  return str.replace(/_([a-z0-9])/g, (_, char) => char.toUpperCase());
}

function convertKeys(obj: unknown): unknown {
  if (Array.isArray(obj)) return obj.map(convertKeys);
  if (obj !== null && typeof obj === 'object') {
    return Object.fromEntries(
      Object.entries(obj).map(([k, v]) => [snakeToCamel(k), convertKeys(v)])
    );
  }
  return obj;
}

function attachAuth(instance: AxiosInstance): AxiosInstance {
  instance.interceptors.request.use(config => {
    try {
      const raw = localStorage.getItem('neuradex-auth');
      if (raw) {
        const stored = JSON.parse(raw);
        const token = stored?.state?.token;
        if (token) config.headers['Authorization'] = `Bearer ${token}`;
      }
    } catch {}
    return config;
  });
  return instance;
}

/** The backend's own login failures (app/api/auth.py get_current_user). Other
 *  401s, such as a broker refusing its credentials, must not log the user out. */
const LOGIN_GONE = /^(Authentication required|Session expired|Invalid session token|Session has been invalidated)/;
let redirecting = false;

/** Send the user to the login page when the server says their login is gone.
 *  Until 2026-12-18 nothing did: a tab open past the 24 h token life kept
 *  showing pages that each failed with "Could not load". */
function redirectIfLoginExpired(error: unknown): void {
  if (!axios.isAxiosError(error) || error.response?.status !== 401) return;
  const url = error.config?.url || '';
  const detail = (error.response.data as { detail?: unknown } | undefined)?.detail;
  if (url.includes('/api/auth/') || typeof detail !== 'string' || !LOGIN_GONE.test(detail)) return;
  if (redirecting) return;
  const base = '/neuradex';
  const path = window.location.pathname.startsWith(base) ? window.location.pathname.slice(base.length) || '/' : '/';
  if (path.startsWith('/login') || path.startsWith('/signup')) return;
  redirecting = true;
  useAuthStore.getState().clearAuth();
  window.location.assign(`${base}/login?next=${encodeURIComponent(path + window.location.search)}`);
}

class ApiService {
  private api: AxiosInstance;
  /** Same auth and base URL, but NO response transform. The app-wide instance
   *  camelCases every key, which is right for components and wrong for the
   *  System Map's request runner: a tool for inspecting what an endpoint
   *  actually returns must not rewrite the payload on the way in. */
  private rawApi: AxiosInstance;

  constructor() {
    this.api = attachAuth(axios.create({
      baseURL: API_BASE_URL,
      headers: { 'Content-Type': 'application/json' },
    }));

    this.api.interceptors.response.use(response => {
      response.data = convertKeys(response.data);
      return response;
    }, error => {
      redirectIfLoginExpired(error);
      return Promise.reject(error);
    });

    this.rawApi = attachAuth(axios.create({
      baseURL: API_BASE_URL,
      headers: { 'Content-Type': 'application/json' },
    }));
  }

  /** Execute an arbitrary endpoint — the System Map's "try it" runner.
   *  Returns the response verbatim (no key transform) and never throws on a
   *  non-2xx: an error body is exactly what you are trying to see. */
  async executeRequest(
    method: string,
    url: string,
    opts: { params?: Record<string, any>; data?: any } = {},
  ): Promise<{ status: number; statusText: string; durationMs: number; data: any; headers: any; error?: string }> {
    const started = performance.now();
    try {
      const r = await this.rawApi.request({
        method: method.toLowerCase() as any,
        url,
        params: opts.params,
        data: opts.data,
        validateStatus: () => true,
        timeout: 60000,
      });
      return {
        status: r.status, statusText: r.statusText,
        durationMs: Math.round(performance.now() - started),
        data: r.data, headers: r.headers,
      };
    } catch (e: any) {
      // Network-level failure: no response at all (CORS, timeout, DNS).
      return {
        status: 0, statusText: 'no response',
        durationMs: Math.round(performance.now() - started),
        data: null, headers: {}, error: e?.message || 'request failed',
      };
    }
  }

  // Auth API
  async login(req: LoginRequest): Promise<ApiResponse<AuthResponse>> {
    const response = await this.api.post('/api/auth/login', req);
    return response.data;
  }

  async signupSendOtp(req: SignupSendOtpRequest): Promise<ApiResponse<null>> {
    const response = await this.api.post('/api/auth/signup/send-otp', req);
    return response.data;
  }

  async signupVerifyOtp(req: SignupVerifyOtpRequest): Promise<ApiResponse<null>> {
    const response = await this.api.post('/api/auth/signup/verify-otp', req);
    return response.data;
  }

  async signupComplete(req: SignupCompleteRequest): Promise<ApiResponse<AuthResponse>> {
    const response = await this.api.post('/api/auth/signup/complete', req);
    return response.data;
  }

  async getMe(): Promise<ApiResponse<{ broker: string; email: string; authenticated: boolean }>> {
    const response = await this.api.get('/api/auth/me');
    return response.data;
  }

  async getProfile(): Promise<ApiResponse<{ name: string; email: string; initials: string; accountId: string; broker: string }>> {
    const response = await this.api.get('/api/auth/profile');
    return response.data;
  }

  async getGrowwStatus(): Promise<ApiResponse<{
    status: string; tokenExpiry: string | null; timeRemainingSeconds: number | null;
    failureCount: number; failureReason: string; lastAttempt: string | null; hasToken: boolean;
    keyType: 'approval' | 'totp'; unattended: boolean;
  }>> {
    const response = await this.api.get('/api/auth/groww/status');
    return response.data;
  }

  async refreshGrowwToken(): Promise<ApiResponse<{ success: boolean; expires: string | null; error?: string }>> {
    const response = await this.api.post('/api/auth/groww/refresh');
    return response.data;
  }

  async updateGrowwCredentials(
    apiKey: string,
    apiSecret: string,
    keyType: 'approval' | 'totp' = 'approval',
  ): Promise<ApiResponse<{ success: boolean; expires: string | null; error?: string }>> {
    const response = await this.api.put('/api/auth/groww/credentials', {
      api_key: apiKey, api_secret: apiSecret, key_type: keyType,
    });
    return response.data;
  }

  // Stocks API
  async getStocks(): Promise<ApiResponse<Stock[]>> {
    try {
      const response = await this.api.get('/api/stocks/');
      return response.data;
    } catch (error) {
      console.error('Error fetching stocks:', error);
      throw error;
    }
  }

  async getStock(symbol: string): Promise<ApiResponse<Stock>> {
    try {
      const response = await this.api.get(`/api/stocks/${symbol}`);
      return response.data;
    } catch (error) {
      console.error(`Error fetching stock ${symbol}:`, error);
      throw error;
    }
  }

  async getCandlesticks(
    symbol: string,
    period: string = '1h',
    limit: number = 100
  ): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.get(
        `/api/stocks/${symbol}/candlesticks`,
        {
          params: { period, limit },
        }
      );
      return response.data;
    } catch (error) {
      console.error(`Error fetching candlesticks for ${symbol}:`, error);
      throw error;
    }
  }

  async getDirectoryList(params: {
    page?: number; limit?: number; q?: string; sector?: string; exchange?: string;
  }): Promise<any> {
    const response = await this.api.get('/api/stocks/directory/list', { params });
    return response.data;
  }

  async getDirectoryPrices(symbols: string[]): Promise<any> {
    const response = await this.api.post('/api/stocks/directory/prices', { symbols });
    return response.data;
  }

  async getSentiment(symbol: string): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.get(`/api/stocks/${symbol}/sentiment`);
      return response.data;
    } catch (error) {
      console.error(`Error fetching sentiment for ${symbol}:`, error);
      throw error;
    }
  }

  // Predictions API
  async getPrediction(symbol: string): Promise<ApiResponse<Prediction>> {
    try {
      const response = await this.api.get(`/api/predictions/${symbol}`);
      return response.data;
    } catch (error) {
      console.error(`Error fetching prediction for ${symbol}:`, error);
      throw error;
    }
  }

  async getCustomAnalysis(
    symbol: string,
    timeframe?: string
  ): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.post(
        `/api/predictions/${symbol}/custom-analysis`,
        { timeframe }
      );
      return response.data;
    } catch (error) {
      console.error(`Error getting custom analysis for ${symbol}:`, error);
      throw error;
    }
  }

  async getPredictionHistory(
    symbol: string,
    limit: number = 10
  ): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.get(
        `/api/predictions/${symbol}/history`,
        { params: { limit } }
      );
      return response.data;
    } catch (error) {
      console.error(`Error fetching prediction history for ${symbol}:`, error);
      throw error;
    }
  }

  async getAccuracyStats(): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.get('/api/predictions/accuracy/stats');
      return response.data;
    } catch (error) {
      console.error('Error fetching accuracy stats:', error);
      throw error;
    }
  }

  // Portfolio API
  async getPortfolio(): Promise<ApiResponse<Portfolio>> {
    try {
      const response = await this.api.get('/api/portfolio/');
      return response.data;
    } catch (error) {
      console.error('Error fetching portfolio:', error);
      throw error;
    }
  }

  async addToPortfolio(
    symbol: string,
    quantity: number,
    purchasePrice: number
  ): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.post('/api/portfolio/add', {
        symbol,
        quantity,
        purchase_price: purchasePrice,
      });
      return response.data;
    } catch (error) {
      console.error('Error adding to portfolio:', error);
      throw error;
    }
  }

  async getPerformance(): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.get('/api/portfolio/performance');
      return response.data;
    } catch (error) {
      console.error('Error fetching performance:', error);
      throw error;
    }
  }

  async listOrders(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/orders/', { timeout: 20000 });
    return response.data;
  }

  async cancelOrder(orderId: string, segment = 'CASH'): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/orders/cancel', { order_id: orderId, segment });
    return response.data;
  }

  async investPlan(amount: number, maxStocks = 6): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/portfolio/invest-plan', {
      params: { amount, max_stocks: maxStocks }, timeout: 20000,
    });
    return response.data;
  }

  async optimizePortfolio(refresh = false): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/portfolio/optimize', {
      params: { refresh }, timeout: 90000,
    });
    return response.data;
  }

  async sectorExposure(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/portfolio/sector-exposure', { timeout: 30000 });
    return response.data;
  }

  async fundBaskets(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/portfolio/fund-baskets', { timeout: 30000 });
    return response.data;
  }

  async investBasket(basket: string, amount: number): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/portfolio/fund-baskets/invest', {
      params: { basket, amount }, timeout: 30000,
    });
    return response.data;
  }

  async portfolioHealth(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/portfolio/health', { timeout: 30000 });
    return response.data;
  }
  async aiModels(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/ai-engine/models', { timeout: 30000 });
    return response.data;
  }
  async setAiModel(name: string, body: { enabled?: boolean; weight?: number; clearWeight?: boolean }): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/ai-engine/models', {
      name, enabled: body.enabled, weight: body.weight, clear_weight: body.clearWeight ?? false,
    });
    return response.data;
  }
  async trainGbm(maxSymbols = 250): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/ai-engine/gbm/train', {}, { params: { max_symbols: maxSymbols }, timeout: 300000 });
    return response.data;
  }
  async themes(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/portfolio/themes', { timeout: 90000 });
    return response.data;
  }
  async themeAnalytics(id: string): Promise<ApiResponse<any>> {
    const response = await this.api.get(`/api/portfolio/themes/${id}/analytics`, { timeout: 90000 });
    return response.data;
  }
  async themeRebalance(id: string, held?: string): Promise<ApiResponse<any>> {
    const response = await this.api.get(`/api/portfolio/themes/${id}/rebalance`, {
      params: held ? { held } : {}, timeout: 60000,
    });
    return response.data;
  }
  async sipPlanner(p: { goalAmount?: number; years?: number; risk?: string; currentCorpus?: number; monthly?: number }): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/portfolio/sip-planner', { params: {
      goal_amount: p.goalAmount ?? 0, years: p.years ?? 10, risk: p.risk ?? 'moderate',
      current_corpus: p.currentCorpus ?? 0, monthly: p.monthly ?? 0,
    } });
    return response.data;
  }
  async taxHarvest(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/portfolio/tax-harvest', { timeout: 30000 });
    return response.data;
  }
  async portfolioBenchmark(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/portfolio/benchmark', { timeout: 60000 });
    return response.data;
  }
  async portfolioAdvisor(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/portfolio/advisor', { timeout: 90000 });
    return response.data;
  }
  async riskLab(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/portfolio/risk-lab', { timeout: 90000 });
    return response.data;
  }

  // ── Delivery (multi-day) paper-trading autopilot ──
  async deliveryPortfolios(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/delivery-paper/portfolios', { timeout: 20000 });
    return response.data;
  }
  async createDeliveryPortfolio(body: { name?: string; capital?: number; maxPositions?: number; targetPct?: number; stopPct?: number }): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/delivery-paper/portfolios', {
      name: body.name, capital: body.capital, max_positions: body.maxPositions,
      target_pct: body.targetPct, stop_pct: body.stopPct,
    });
    return response.data;
  }
  async deleteDeliveryPortfolio(id: string): Promise<ApiResponse<any>> {
    const response = await this.api.delete(`/api/delivery-paper/portfolios/${id}`);
    return response.data;
  }
  async enableDeliveryPaper(enabled: boolean): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/delivery-paper/enable', { enabled }, { timeout: 40000 });
    return response.data;
  }
  async deliveryPaperTick(): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/delivery-paper/tick', {}, { timeout: 40000 });
    return response.data;
  }
  async paperTestOptimized(capital = 200000): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/delivery-paper/from-optimize', { capital }, { timeout: 60000 });
    return response.data;
  }
  async paperTestTheme(themeId: string, capital = 200000): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/delivery-paper/from-theme', { theme_id: themeId, capital }, { timeout: 60000 });
    return response.data;
  }

  // ── Mutual Funds (real NAV/returns via AMFI/mfapi) ──
  async mfSearch(q: string): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/mutual-funds/search', { params: { q }, timeout: 25000 });
    return response.data;
  }
  async mfScheme(code: number): Promise<ApiResponse<any>> {
    const response = await this.api.get(`/api/mutual-funds/scheme/${code}`, { timeout: 20000 });
    return response.data;
  }
  async mfHoldings(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/mutual-funds/holdings', { timeout: 40000 });
    return response.data;
  }
  async mfAddHolding(body: { schemeCode: number; units?: number; invested?: number }): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/mutual-funds/holdings', {
      scheme_code: body.schemeCode, units: body.units, invested: body.invested,
    });
    return response.data;
  }
  async mfRemoveHolding(code: number): Promise<ApiResponse<any>> {
    const response = await this.api.delete(`/api/mutual-funds/holdings/${code}`);
    return response.data;
  }
  async mfCategories(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/mutual-funds/categories');
    return response.data;
  }
  async mfScreener(category: string, limit = 20, sort: 'return' | 'risk' = 'return'): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/mutual-funds/screener', { params: { category, limit, sort }, timeout: 60000 });
    return response.data;
  }
  async mfScan(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/mutual-funds/scan', { timeout: 60000 });
    return response.data;
  }
  async mfOptimize(risk = 'moderate'): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/mutual-funds/optimize', { params: { risk }, timeout: 90000 });
    return response.data;
  }
  async mfAll(q = '', page = 1, limit = 25): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/mutual-funds/all', { params: { q, page, limit }, timeout: 60000 });
    return response.data;
  }
  async mfParseCas(file: File, password: string): Promise<ApiResponse<any>> {
    const form = new FormData();
    form.append('file', file);
    form.append('password', password);
    // This instance defaults every request to Content-Type: application/json,
    // which for a FormData body makes axios JSON-encode it instead of sending
    // multipart (see transformRequest's hasJSONContentType branch). Overriding
    // it here to multipart/form-data avoids that; axios still lets the
    // browser fill in the real boundary since it detects the FormData body.
    const response = await this.api.post('/api/mutual-funds/cas/parse', form, {
      headers: { 'Content-Type': 'multipart/form-data' }, timeout: 60000,
    });
    return response.data;
  }
  async mfImportCas(rows: { schemeCode: number; units?: number | null; invested?: number | null }[]): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/mutual-funds/cas/import',
      rows.map(r => ({ scheme_code: r.schemeCode, units: r.units, invested: r.invested })),
      { timeout: 40000 });
    return response.data;
  }

  async getAlerts(): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.get('/api/portfolio/alerts');
      return response.data;
    } catch (error) {
      console.error('Error fetching alerts:', error);
      throw error;
    }
  }

  async createAlert(
    symbol: string,
    alertType: string,
    condition: string
  ): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.post('/api/portfolio/alerts', {
        symbol,
        alert_type: alertType,
        condition,
        enabled: true,
      });
      return response.data;
    } catch (error) {
      console.error('Error creating alert:', error);
      throw error;
    }
  }

  // Risk Analytics API
  async getRiskVar(): Promise<ApiResponse<RiskMetrics>> {
    try {
      const response = await this.api.get('/api/risk/var');
      return response.data;
    } catch (error) {
      console.error('Error fetching risk metrics:', error);
      throw error;
    }
  }

  async getStressTest(): Promise<ApiResponse<StressTestResult>> {
    try {
      const response = await this.api.get('/api/risk/stress-test');
      return response.data;
    } catch (error) {
      console.error('Error fetching stress test:', error);
      throw error;
    }
  }

  async getFactorAnalysis(): Promise<ApiResponse<FactorAnalysis>> {
    try {
      const response = await this.api.get('/api/risk/factors');
      return response.data;
    } catch (error) {
      console.error('Error fetching factor analysis:', error);
      throw error;
    }
  }

  async getOptimization(): Promise<ApiResponse<OptimizationResult>> {
    try {
      const response = await this.api.get('/api/risk/optimization');
      return response.data;
    } catch (error) {
      console.error('Error fetching optimization:', error);
      throw error;
    }
  }

  async getOptimizationAnalysis(model?: string): Promise<ApiResponse<{ analysis: string; modelUsed: string; generatedAt: string }>> {
    try {
      const params = model ? { model } : {};
      const response = await this.api.get('/api/risk/optimization/analyze', { params });
      return response.data;
    } catch (error) {
      console.error('Error fetching optimization analysis:', error);
      throw error;
    }
  }

  // Orders API
  async placeOrder(order: OrderRequest): Promise<ApiResponse<OrderResponse>> {
    try {
      const response = await this.api.post('/api/orders/', {
        symbol: order.symbol,
        quantity: order.quantity,
        transaction_type: order.transactionType,
        order_type: order.orderType,
        price: order.price,
        product: order.product ?? 'CNC',
        exchange: order.exchange ?? 'NSE',
      });
      return response.data;
    } catch (error) {
      console.error('Error placing order:', error);
      throw error;
    }
  }

  // AI Agent API
  async getAgentStocks(): Promise<ApiResponse<AgentStock[]>> {
    try {
      const response = await this.api.get('/api/agent/stocks');
      return response.data;
    } catch (error) {
      console.error('Error fetching agent stocks:', error);
      throw error;
    }
  }

  async getOllamaModels(): Promise<{ status: string; data: string[]; current: string; error?: string }> {
    try {
      const response = await this.api.get('/api/agent/models');
      return response.data;
    } catch (error) {
      console.error('Error fetching Ollama models:', error);
      return { status: 'error', data: [], current: 'llama3.2' };
    }
  }

  async analyzeStock(symbol: string, model?: string): Promise<ApiResponse<AIAnalysis>> {
    try {
      const params = model ? { model } : {};
      const response = await this.api.post(`/api/agent/analyze/${symbol}`, null, { params });
      return response.data;
    } catch (error) {
      console.error(`Error analyzing ${symbol}:`, error);
      throw error;
    }
  }

  // Backtest API
  async getStrategies(): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.get('/api/backtest/strategies');
      return response.data;
    } catch (error) {
      console.error('Error fetching strategies:', error);
      throw error;
    }
  }

  async runBacktest(payload: {
    symbol: string;
    strategy: string;
    start_date: string;
    end_date: string;
    initial_capital: number;
    commission: number;
    params: Record<string, number>;
  }): Promise<ApiResponse<BacktestResult>> {
    try {
      const response = await this.api.post('/api/backtest/run', payload);
      return response.data;
    } catch (error) {
      console.error('Error running backtest:', error);
      throw error;
    }
  }

  async getLiveSignal(
    symbol: string,
    strategy: string,
    params: Record<string, number>
  ): Promise<ApiResponse<LiveSignal>> {
    try {
      const response = await this.api.get(`/api/backtest/live-signal/${symbol}`, {
        params: { strategy, ...params },
      });
      return response.data;
    } catch (error) {
      console.error('Error fetching live signal:', error);
      throw error;
    }
  }

  async runDayAutopilot(payload: {
    symbol: string;
    date: string;
    capital: number;
    model?: string;
  }): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.post('/api/backtest/day-autopilot', payload);
      return response.data;
    } catch (error) {
      console.error('Error running day autopilot:', error);
      throw error;
    }
  }

  async getPriorLevels(symbol: string, date: string): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.get(`/api/backtest/levels/${symbol}`, { params: { date } });
      return response.data;
    } catch {
      return { status: 'error', data: {} } as any;   // no lines is a fine outcome
    }
  }

  async getIntradayCandles(symbol: string, date: string, realOnly = false,
                           interval = 5): Promise<ApiResponse<any>> {
    try {
      // real_only=true makes the endpoint 422 instead of returning simulated
      // candles — used when loading scroll-back history, so synthetic bars can
      // never be prepended onto a chart of real trading.
      const response = await this.api.get(`/api/backtest/intraday-candles/${symbol}`,
        { params: { date, real_only: realOnly, interval } });
      return response.data;
    } catch (error) {
      console.error('Error fetching intraday candles:', error);
      throw error;
    }
  }

  async agentStep(payload: {
    symbol: string;
    date: string;
    candles: any[];
    position: 'NONE' | 'LONG';
    entryPrice: number;
    entryTime: string;
    entryQty: number;
    capital: number;
    model?: string;
  }): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.post('/api/backtest/agent-step', {
        symbol:      payload.symbol,
        date:        payload.date,
        candles:     payload.candles,
        position:    payload.position,
        entry_price: payload.entryPrice,
        entry_time:  payload.entryTime,
        entry_qty:   payload.entryQty,
        capital:     payload.capital,
        model:       payload.model,
      });
      return response.data;
    } catch (error) {
      console.error('Error calling agent step:', error);
      throw error;
    }
  }

  async progressiveStart(payload: {
    symbol: string; date: string; start_time: string;
    capital: number; model?: string; real_only?: boolean;
  }): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.post('/api/backtest/progressive/start', payload);
      return response.data;
    } catch (error) {
      console.error('Error starting progressive session:', error);
      throw error;
    }
  }

  async progressiveStep(payload: {
    symbol: string; date: string; current_time: string;
    capital: number; cash: number;
    position: 'NONE' | 'LONG'; quantity: number;
    entry_price: number; entry_time: string | null;
    trades: any[]; model?: string; real_only?: boolean;
  }): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.post('/api/backtest/progressive/step', payload);
      return response.data;
    } catch (error) {
      console.error('Error running progressive step:', error);
      throw error;
    }
  }

  async paperTradingStatus(): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.get('/api/paper-trading/status');
      return response.data;
    } catch (error) {
      console.error('Error fetching paper trading status:', error);
      throw error;
    }
  }

  async paperTradingStart(payload: {
    symbol: string;
    capital: number;
    model?: string;
  }): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.post('/api/paper-trading/start', payload);
      return response.data;
    } catch (error) {
      console.error('Error starting paper trading session:', error);
      throw error;
    }
  }

  async paperTradingTick(symbol: string, params?: {
    position?: string; entry_price?: number; quantity?: number;
  }): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.get(`/api/paper-trading/tick/${symbol}`, { params });
      return response.data;
    } catch (error) {
      console.error('Error fetching live tick:', error);
      throw error;
    }
  }

  async paperTradingPlaceOrder(payload: {
    symbol: string; action: string; quantity: number;
    order_type?: string; price?: number; product?: string; exchange?: string;
  }): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.post('/api/paper-trading/place-order', payload);
      return response.data;
    } catch (error) {
      console.error('Error placing order:', error);
      throw error;
    }
  }

  async paperTradingStep(payload: {
    symbol: string;
    capital: number;
    cash: number;
    position: 'NONE' | 'LONG';
    quantity: number;
    entry_price: number;
    entry_time: string | null;
    trades: any[];
    model?: string;
  }): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.post('/api/paper-trading/step', payload);
      return response.data;
    } catch (error) {
      console.error('Error running paper trading step:', error);
      throw error;
    }
  }

  // ── AI Engine ──────────────────────────────────────────────────────────────

  async aiEngineAnalyze(payload: {
    symbol: string;
    candles: any[];
    context?: Record<string, any>;
    capital?: number;
    position?: 'NONE' | 'LONG';
  }): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.post('/api/ai-engine/analyze', payload);
      return response.data;
    } catch (error) {
      console.error('Error calling AI engine analyze:', error);
      throw error;
    }
  }

  async aiEngineOutcome(payload: {
    predictionId: string;
    symbol: string;
    entryPrice: number;
    exitPrice: number;
    pnl: number;
    pnlPct: number;
  }): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.post('/api/ai-engine/outcome', {
        prediction_id: payload.predictionId,
        symbol:        payload.symbol,
        entry_price:   payload.entryPrice,
        exit_price:    payload.exitPrice,
        pnl:           payload.pnl,
        pnl_pct:       payload.pnlPct,
      });
      return response.data;
    } catch (error) {
      console.error('Error recording AI engine outcome:', error);
      throw error;
    }
  }

  async aiEnginePerformance(): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.get('/api/ai-engine/performance');
      return response.data;
    } catch (error) {
      console.error('Error fetching AI engine performance:', error);
      throw error;
    }
  }

  async agentActionTrend(agent: string, action: string): Promise<any> {
    const response = await this.api.get('/api/ai-engine/agent-action-trend', { params: { agent, action } });
    return response.data;
  }

  async aiEngineHistory(symbol?: string, limit = 20): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.get('/api/ai-engine/history', {
        params: { symbol, limit },
      });
      return response.data;
    } catch (error) {
      console.error('Error fetching AI engine history:', error);
      throw error;
    }
  }

  async aiEngineWeights(): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.get('/api/ai-engine/weights');
      return response.data;
    } catch (error) {
      console.error('Error fetching AI engine weights:', error);
      throw error;
    }
  }

  // ── Pattern Memory bank ─────────────────────────────────────────────────────
  async memoryStats(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/ai-engine/memory/stats');
    return response.data;
  }

  async learningSummary(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/ai-engine/learning-summary');
    return response.data;
  }

  // ── AI watchlist (self-running scanner) + autopilot + learning curve ────────
  async aiWatchlist(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/ai-engine/watchlist');
    return response.data;
  }
  async scanWatchlist(): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/ai-engine/watchlist/scan');
    return response.data;
  }
  async getScanStatus(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/ai-engine/scan-status', { timeout: 8000 });
    return response.data;
  }
  async scanEvaluation(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/ai-engine/scan-evaluation');
    return response.data;
  }
  async getTradeGate(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/ai-engine/trade-gate');
    return response.data;
  }
  async setTradeGate(mode: string): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/ai-engine/trade-gate', { mode });
    return response.data;
  }
  async getRanked(limit = 100): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/ai-engine/ranked', { params: { limit }, timeout: 20000 });
    return response.data;
  }
  async getMarketGainers(limit = 25): Promise<ApiResponse<MarketGainersData>> {
    const response = await this.api.get('/api/ai-engine/gainers', { params: { limit }, timeout: 10000 });
    return response.data;
  }
  async getWatchlistConfig(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/ai-engine/watchlist-config');
    return response.data;
  }
  async setWatchlistConfig(max: number): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/ai-engine/watchlist-config', { max });
    return response.data;
  }
  async scanDiff(limit = 60): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/ai-engine/scan-diff', { params: { limit }, timeout: 20000 });
    return response.data;
  }
  async getAgradeWatch(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/ai-engine/agrade-watch');
    return response.data;
  }
  async addAgradeWatch(symbol: string): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/ai-engine/agrade-watch/add', null, { params: { symbol } });
    return response.data;
  }
  async patternModelStatus(): Promise<any> {
    const response = await this.api.get('/api/ai-engine/pattern-model/status');
    return response.data;
  }
  async patternModelCurve(limit = 200): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/ai-engine/pattern-model/curve', { params: { limit } });
    return response.data;
  }
  async trainPatternModel(body: { lookbackDays?: number; horizon?: number; stride?: number } = {}): Promise<any> {
    const response = await this.api.post('/api/ai-engine/pattern-model/train', {
      lookback_days: body.lookbackDays ?? 365, horizon: body.horizon ?? 3, stride: body.stride ?? 1,
    });
    return response.data;
  }
  async getAutopilot(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/ai-engine/autopilot');
    return response.data;
  }
  async setAutopilot(enabled: boolean, mode: 'paper' | 'backtest' = 'paper'): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/ai-engine/autopilot', { enabled, mode });
    return response.data;
  }
  async resetBacktestCursor(): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/ai-engine/autopilot/reset-cursor');
    return response.data;
  }
  async setAutopilotPaperTiming(mode: 'normal' | 'aggressive'): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/ai-engine/autopilot/paper-timing', { mode });
    return response.data;
  }
  async setAutopilotBatchSize(batchSize: number): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/ai-engine/autopilot/batch-size', { batch_size: batchSize });
    return response.data;
  }
  async setAutopilotSpeed(speed: number): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/ai-engine/autopilot/speed', { speed });
    return response.data;
  }
  async learningCurve(source = 'PAPER,LIVE,REPLAY', window = 50): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/ai-engine/learning-curve', { params: { source, window } });
    return response.data;
  }
  async learningEvents(): Promise<any> {
    const response = await this.api.get('/api/ai-engine/learning-events');
    return response.data;
  }
  async addLearningEvent(ev: { title: string; detail?: string; category?: string; occurredAt?: string }): Promise<any> {
    const response = await this.api.post('/api/ai-engine/learning-events', {
      title: ev.title, detail: ev.detail ?? '', category: ev.category ?? 'update',
      occurred_at: ev.occurredAt,
    });
    return response.data;
  }

  async memoryQuery(payload: { symbol: string; candles: any[] }): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/ai-engine/memory/query', payload);
    return response.data;
  }

  async memorySeed(payload: {
    symbols?: string[];
    lookback_days?: number;
    horizon?: number;
    stride?: number;
    max_per_symbol?: number;
  } = {}): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/ai-engine/memory/seed', payload);
    return response.data;
  }

  async memorySweep(): Promise<any> {
    const response = await this.api.post('/api/ai-engine/memory/sweep?background=true');
    return response.data;
  }

  async memorySweepStatus(): Promise<any> {
    const response = await this.api.get('/api/ai-engine/memory/sweep/status');
    return response.data;
  }

  // Health check
  async healthCheck(): Promise<ApiResponse<any>> {
    try {
      const response = await this.api.get('/health');
      return response.data;
    } catch (error) {
      console.error('Health check failed:', error);
      throw error;
    }
  }

  // ── Live trading sessions (server-side, background-persistent) ──────────────
  async sessionStart(payload: {
    mode: 'replay' | 'paper'; symbol: string; date?: string;
    start_time?: string; capital?: number; speed?: number; model?: string;
    max_hold_minutes?: number; timing_mode?: 'normal' | 'aggressive';
  }): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/sessions/start', payload);
    return response.data;
  }

  async setAutoScan(enabled?: boolean, interval?: number): Promise<ApiResponse<any>> {
    const params: Record<string, unknown> = {};
    if (enabled !== undefined) params.enabled = enabled;
    if (interval !== undefined) params.interval = interval;
    const response = await this.api.post('/api/ai-engine/auto-scan', null, { params });
    return response.data;
  }

  async getRegimeDetail(): Promise<any> {
    const response = await this.api.get('/api/ai-engine/regime-detail');
    return response.data;
  }

  async getTradeAgentDetail(sessionId: string): Promise<any> {
    const response = await this.api.get(`/api/ai-engine/trade-agent-detail/${sessionId}`);
    return response.data;
  }

  async getAgentTrades(agent: string, limit = 100): Promise<any> {
    const response = await this.api.get(`/api/ai-engine/agent-trades/${agent}`, { params: { limit } });
    return response.data;
  }

  async sessionList(statusFilter?: string): Promise<ApiResponse<any>> {
    const params = statusFilter ? { status: statusFilter } : {};
    const response = await this.api.get('/api/sessions', { params });
    return response.data;
  }

  async sessionGet(id: string): Promise<ApiResponse<any>> {
    const response = await this.api.get(`/api/sessions/${id}`);
    return response.data;
  }

  /** Why this session's trades lost, and what the agents voted at each entry.
   *  `narrative` adds an LLM write-up of the computed facts and costs an 8B
   *  call, so the UI loads the facts first and asks for prose on demand. */
  async sessionPostmortem(id: string, narrative = false): Promise<any> {
    const response = await this.api.get(`/api/sessions/${id}/postmortem`,
      { params: narrative ? { narrative: true } : {} });
    return response.data;
  }

  /** Why ONE trade ended the way it did: setup and indicators at entry, every
   *  agent's vote with its stated reasoning, the price path between entry and
   *  exit, and the exit that booked it. */
  async tradePostmortem(tradeId: string): Promise<any> {
    const response = await this.api.get(`/api/sessions/trade-postmortem/${tradeId}`);
    return response.data;
  }

  /** Every gate and ensemble knob, with defaults, bounds and evidence. */
  async getControls(): Promise<any> {
    const response = await this.api.get('/api/ai-engine/controls');
    return response.data;
  }

  /** Bounds are enforced server-side; a rejection comes back as a 400. */
  async setControl(id: string, value: any): Promise<any> {
    const response = await this.api.post(`/api/ai-engine/controls/${id}`, { value });
    return response.data;
  }

  /** Pass "all" to clear every override. */
  async resetControl(id: string): Promise<any> {
    const response = await this.api.post(`/api/ai-engine/controls/${id}/reset`);
    return response.data;
  }

  /** Corpus-wide per-agent BUY-lift. Not session-scoped. */
  async agentCulpability(): Promise<any> {
    const response = await this.api.get('/api/sessions/agent-culpability');
    return response.data;
  }

  async sessionStop(id: string): Promise<ApiResponse<any>> {
    const response = await this.api.post(`/api/sessions/${id}/stop`);
    return response.data;
  }

  async sessionSpeed(id: string, speed: number): Promise<ApiResponse<any>> {
    const response = await this.api.post(`/api/sessions/${id}/speed`, { speed });
    return response.data;
  }

  async sessionDelete(id: string): Promise<ApiResponse<any>> {
    const response = await this.api.delete(`/api/sessions/${id}`);
    return response.data;
  }

  async getPaperConfig(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/sessions/paper-config');
    return response.data;
  }

  async setPaperConfig(noEntryAfter: string, squareoffAfter: string): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/sessions/paper-config', {
      no_entry_after: noEntryAfter,
      squareoff_after: squareoffAfter,
    });
    return response.data;
  }

  // Market-data providers (Groww, Yahoo, Alpha Vantage, …) and their availability
  async getDataProviders(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/backtest/providers');
    return response.data;
  }

  // Settings — provider configuration (auth required)
  async getProviderSettings(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/settings/providers');
    return response.data;
  }

  async updateProviderSettings(payload: {
    order?: string[]; disabled?: string[]; keys?: Record<string, string>; primary?: string;
  }): Promise<ApiResponse<any>> {
    const response = await this.api.put('/api/settings/providers', payload);
    return response.data;
  }

  // Microservice health — backend proxies checks on the Docker network
  async getServicesHealth(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/agent/services/health', { timeout: 6000 });
    return response.data;
  }

  async getLlmStatus(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/ai-engine/llm-status', { timeout: 6000 });
    return response.data;
  }

  // ── Docker system control (floating system-status panel) ──────────────────
  async getDockerServices(fresh = false): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/system/services', {
      timeout: 20000,
      params: fresh ? { fresh: true } : undefined,
    });
    return response.data;
  }

  async controlDockerService(name: string, action: 'start' | 'stop' | 'restart'): Promise<ApiResponse<any>> {
    const response = await this.api.post(`/api/system/services/${name}/${action}`, null, { timeout: 35000 });
    return response.data;
  }

  async restartAllDockerServices(): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/system/restart-all', null, { timeout: 120000 });
    return response.data;
  }

  async candleCoverage(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/system/candles/coverage', { timeout: 15000 });
    return response.data;
  }

  // ── Live architecture monitor (on-demand; see backend app/api/monitor.py) ───
  // The snapshot sweep is expensive, so it only runs while a session is armed.
  // startMonitor arms it, heartbeat keeps it alive while the page is open, and
  // stopMonitor disarms on close; the server-side TTL covers a dead browser.
  async startMonitor(): Promise<any> {
    const response = await this.api.post('/api/monitor/session/start', null, { timeout: 10000 });
    return response.data;
  }

  async heartbeatMonitor(): Promise<any> {
    const response = await this.api.post('/api/monitor/session/heartbeat', null, { timeout: 10000 });
    return response.data;
  }

  async stopMonitor(): Promise<any> {
    const response = await this.api.post('/api/monitor/session/stop', null, { timeout: 10000 });
    return response.data;
  }

  async getMonitorSnapshot(): Promise<any> {
    const response = await this.api.get('/api/monitor/snapshot', { timeout: 45000 });
    return response.data;
  }

  async getMonitorLogs(name: string, tail = 200): Promise<any> {
    const response = await this.api.get(`/api/monitor/logs/${name}`, {
      params: { tail }, timeout: 20000,
    });
    return response.data;
  }

  /** Code-level detail for one component: entry point, method-level flow with
   *  live-resolved line numbers, queues/tables, gotchas and Kibana deep links. */
  async getMonitorComponent(nodeId: string): Promise<any> {
    const response = await this.api.get(`/api/monitor/component/${nodeId}`, { timeout: 20000 });
    return response.data;
  }

  /** Frontend pages/components that call the API, derived by parsing the repo. */
  async getMonitorPages(): Promise<any> {
    const response = await this.api.get('/api/monitor/pages', { timeout: 20000 });
    return response.data;
  }

  /** One page: every API call it makes, what triggers it, and the end-to-end
   *  chain from call site → nginx → backend handler. */
  async getMonitorPage(name: string): Promise<any> {
    const response = await this.api.get(`/api/monitor/page/${name}`, { timeout: 20000 });
    return response.data;
  }

  /** Real request→response exchanges for one API path, read straight from
   *  Elasticsearch. Rendered in-page so request-level debugging does not depend
   *  on Kibana booting over a tunnel. */
  async getMonitorRequests(path: string, limit = 25): Promise<any> {
    const response = await this.api.get('/api/monitor/requests', {
      params: { path, limit }, timeout: 20000,
    });
    return response.data;
  }

  // ── Log store: size, retention window, manual purge ──────────────────────
  async getLogStore(): Promise<any> {
    const r = await this.api.get('/api/monitor/logs-store', { timeout: 20000 });
    return r.data;
  }

  async setLogRetention(days: number): Promise<any> {
    const r = await this.api.post('/api/monitor/logs-store/retention', null,
      { params: { days }, timeout: 20000 });
    return r.data;
  }

  /** Drop indices past the window. `dryRun` reports without deleting. */
  async pruneLogs(dryRun = false): Promise<any> {
    const r = await this.api.post('/api/monitor/logs-store/prune', null,
      { params: { dry_run: dryRun }, timeout: 120000 });
    return r.data;
  }

  /** Destructive: clears every dated index (today's kept unless keepToday=false). */
  async purgeLogs(keepToday = true): Promise<any> {
    const r = await this.api.post('/api/monitor/logs-store/purge', null,
      { params: { keep_today: keepToday }, timeout: 120000 });
    return r.data;
  }

  /** Is the backend publishing decisions into the execution chain? */
  async getPublishFlag(): Promise<any> {
    const r = await this.api.get('/api/monitor/publish-flag', { timeout: 15000 });
    return r.data;
  }

  /** Arm/disarm the execution chain at runtime. Live-behaviour switch: with
   *  this on, decisions reach risk-engine and, if they clear its gate,
   *  trade-executor (paper mode). */
  async setPublishFlag(enabled: boolean): Promise<any> {
    const r = await this.api.post('/api/monitor/publish-flag', null,
      { params: { enabled }, timeout: 15000 });
    return r.data;
  }

  /** Absolute URL for the stop endpoint — `navigator.sendBeacon` takes a raw URL
   *  and cannot go through the axios instance, so it needs the same base the
   *  client is configured with (the app is served under /neuradex, so a bare
   *  relative path would miss the API prefix). */
  monitorStopUrl(): string {
    return `${API_BASE_URL || ''}/api/monitor/session/stop`;
  }

  // ── Data recordings (dedicated dataset capture for a coming trading day) ─────
  async listRecordings(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/recordings');
    return response.data;
  }

  async createRecording(payload: { name?: string; symbols: string[]; note?: string }): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/recordings', payload);
    return response.data;
  }

  async getRecording(id: string): Promise<ApiResponse<any>> {
    const response = await this.api.get(`/api/recordings/${id}`);
    return response.data;
  }

  async updateRecording(id: string, payload: { name?: string; symbols?: string[]; note?: string }): Promise<ApiResponse<any>> {
    const response = await this.api.put(`/api/recordings/${id}`, payload);
    return response.data;
  }

  async deleteRecording(id: string): Promise<ApiResponse<any>> {
    const response = await this.api.delete(`/api/recordings/${id}`);
    return response.data;
  }

  async getRecordingChart(id: string, symbol: string, barSeconds = 60): Promise<ApiResponse<any>> {
    const response = await this.api.get(`/api/recordings/${id}/chart/${symbol}`, {
      params: { bar_seconds: barSeconds }, timeout: 15000,
    });
    return response.data;
  }

  async backtestRecording(id: string, payload: { symbols?: string[]; capital?: number; speed?: number }): Promise<ApiResponse<any>> {
    const response = await this.api.post(`/api/recordings/${id}/backtest`, payload);
    return response.data;
  }

  // Manually run the "auto-record today's A-grade picks" check now, instead of
  // waiting for the next 5-min server-side tick (normally fires itself daily
  // off the premarket scan).
  async syncAgradeRecording(): Promise<ApiResponse<{ created: boolean; recording?: any }>> {
    const response = await this.api.post('/api/recordings/auto-agrade/sync');
    return response.data;
  }

  // Absolute URL to a container's logs page (opens in a new browser tab).
  dockerLogsUrl(name: string): string {
    return `${API_BASE_URL || ''}/api/system/services/${name}/logs`;
  }

  // AI loss-learning: post-mortems on losing trades + aggregated lessons
  async runLossLearning(): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/ai-engine/loss-learning/run', null, { timeout: 90000 });
    return response.data;
  }
  async getLossPostmortems(limit = 50): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/ai-engine/loss-learning/postmortems', { params: { limit } });
    return response.data;
  }
  async getLossLessons(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/ai-engine/loss-learning/lessons');
    return response.data;
  }

  // Feedback-service proxy (browser cannot reach Docker-internal port 8012)
  async getFeedbackStats(): Promise<any> {
    const response = await this.api.get('/api/orders/feedback/stats');
    return response.data;
  }

  async getFeedbackTrades(source?: string, limit = 500): Promise<any> {
    const params: Record<string, any> = { limit };
    if (source && source !== 'ALL') params.source = source;
    const response = await this.api.get('/api/orders/feedback/trades', { params });
    return response.data;
  }

  async getPortfolioMetrics(): Promise<any> {
    const response = await this.api.get('/api/orders/feedback/portfolio-metrics');
    return response.data;
  }

  async getLearningCurve(source = 'PAPER,LIVE,REPLAY', window = 50): Promise<any> {
    const response = await this.api.get(`/api/ai-engine/learning-curve?source=${source}&window=${window}`);
    return response.data;
  }

  async getAgentAccuracy(minTrades = 20): Promise<any> {
    const response = await this.api.get(`/api/orders/feedback/agent-accuracy?min_trades=${minTrades}`);
    return response.data;
  }

  // ── Live Intraday Trading (real Groww MIS orders) ─────────────────────────

  async liveStatus(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/live-trading/status');
    return response.data;
  }

  async liveEnable(payload: { allocated_capital: number; auto_execute: boolean }): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/live-trading/enable', payload);
    return response.data;
  }

  async liveDisable(): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/live-trading/disable');
    return response.data;
  }

  async liveUpdateSettings(payload: {
    conviction_min?: number;
    agreement_min?: number;
    max_capital_pct?: number;
    max_positions?: number;
    allocated_capital?: number;
    auto_execute?: boolean;
  }): Promise<ApiResponse<any>> {
    const response = await this.api.patch('/api/live-trading/settings', payload);
    return response.data;
  }

  async liveEvaluate(payload: {
    symbol: string;
    action: string;
    confidence: number;
    agent_agreement: number;
    current_price: number;
    reasoning?: string;
    prediction_id?: string;
    agent_votes?: Record<string, string>;
  }): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/live-trading/evaluate', payload);
    return response.data;
  }

  async livePlaceOrder(payload: {
    symbol: string;
    action: string;
    quantity: number;
    current_price: number;
    confidence?: number;
    prediction_id?: string;
    reason?: string;
  }): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/live-trading/place-order', payload);
    return response.data;
  }

  async liveReconcile(): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/live-trading/reconcile', {}, { timeout: 20000 });
    return response.data;
  }

  async liveSquareoff(payload: { symbol?: string } = {}): Promise<ApiResponse<any>> {
    const response = await this.api.post('/api/live-trading/squareoff', payload);
    return response.data;
  }

  /** Open live positions. The endpoint reconciles against Groww first, so a
   *  trade placed by hand in the Groww app appears here tagged
   *  source="groww_manual". Timeout is generous because it makes a broker call. */
  async livePositions(): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/live-trading/positions', { timeout: 20000 });
    return response.data;
  }

  async liveHistory(date?: string): Promise<ApiResponse<any>> {
    const response = await this.api.get('/api/live-trading/history', { params: date ? { date } : {} });
    return response.data;
  }

  /** Header-ticker index quotes (NSE, with SENSEX from Yahoo). Cached 20 s server-side. */
  async indices(signal?: AbortSignal): Promise<ApiResponse<IndexQuotes>> {
    const response = await this.api.get('/api/indices', { signal, timeout: 10000 });
    return response.data;
  }

  /** The scanner's shadow opening gap board plus its graded track record. */
  async gapBoard(day?: string, signal?: AbortSignal): Promise<ApiResponse<GapBoardData>> {
    const response = await this.api.get('/api/gap-board', { params: day ? { day } : {}, signal, timeout: 15000 });
    return response.data;
  }

  /** Paper results per trading day, judged across days. */
  async paperScorecard(days = 90, signal?: AbortSignal): Promise<ApiResponse<PaperScorecard>> {
    const response = await this.api.get('/api/paper-scorecard', { params: { days }, signal, timeout: 15000 });
    return response.data;
  }

  /** Live market news and exchange filings, newest first. */
  async newsFeed(params: {
    view: string; hours?: number; symbol?: string; direction?: string; q?: string; limit?: number;
  }, signal?: AbortSignal): Promise<ApiResponse<NewsFeed>> {
    const response = await this.api.get('/api/news/feed', { params, signal, timeout: 15000 });
    return response.data;
  }
}

export default new ApiService();
