from __future__ import annotations

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Tomato Live — Order Dispatch &amp; Live Tracking Backend</title>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500;600&display=swap" rel="stylesheet" />
  <style>
    :root {
      --bg: #090b10;
      --surface: rgba(20, 24, 34, 0.85);
      --surface-2: rgba(28, 33, 47, 0.9);
      --border: rgba(255, 255, 255, 0.08);
      --border-bright: rgba(255, 255, 255, 0.14);
      --text: #f3f5f9;
      --muted: #95a0b5;
      --accent: #ff4d4f;
      --accent-2: #ff9f43;
      --green: #2ed573;
      --blue: #4facfe;
      --purple: #a78bfa;
      --mono: "JetBrains Mono", ui-monospace, SFMono-Regular, monospace;
      --sans: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }

    * { box-sizing: border-box; margin: 0; padding: 0; }

    body {
      font-family: var(--sans);
      background:
        radial-gradient(900px 500px at 15% -5%, rgba(255, 77, 79, 0.18), transparent 60%),
        radial-gradient(700px 450px at 85% 0%, rgba(255, 159, 67, 0.13), transparent 55%),
        radial-gradient(600px 400px at 50% 100%, rgba(79, 172, 254, 0.08), transparent 60%),
        var(--bg);
      color: var(--text);
      min-height: 100vh;
      line-height: 1.5;
      -webkit-font-smoothing: antialiased;
    }

    .container {
      max-width: 1180px;
      margin: 0 auto;
      padding: 28px 22px 64px;
    }

    /* Header */
    header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 16px;
      padding-bottom: 24px;
      border-bottom: 1px solid var(--border);
    }

    .brand {
      display: flex;
      align-items: center;
      gap: 14px;
    }

    .logo {
      width: 44px;
      height: 44px;
      border-radius: 14px;
      background: linear-gradient(135deg, var(--accent), var(--accent-2));
      display: grid;
      place-items: center;
      font-size: 22px;
      box-shadow: 0 8px 28px rgba(255, 77, 79, 0.35);
    }

    .brand h1 {
      font-size: 1.35rem;
      font-weight: 800;
      letter-spacing: -0.02em;
    }

    .brand p {
      font-size: 0.85rem;
      color: var(--muted);
    }

    .nav-actions {
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }

    .pill-status {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 7px 14px;
      border-radius: 999px;
      background: rgba(46, 213, 115, 0.12);
      border: 1px solid rgba(46, 213, 115, 0.32);
      color: var(--green);
      font-size: 0.8rem;
      font-weight: 600;
    }

    .dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: var(--green);
      box-shadow: 0 0 12px var(--green);
      animation: pulse 1.8s ease-in-out infinite;
    }

    @keyframes pulse {
      0%, 100% { transform: scale(1); opacity: 1; }
      50% { transform: scale(1.35); opacity: 0.55; }
    }

    .btn {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      padding: 9px 16px;
      border-radius: 10px;
      font-size: 0.86rem;
      font-weight: 600;
      text-decoration: none;
      border: 1px solid var(--border-bright);
      background: var(--surface);
      color: var(--text);
      cursor: pointer;
      transition: transform 0.15s ease, border-color 0.15s ease, background 0.15s ease;
    }

    .btn:hover {
      transform: translateY(-1px);
      border-color: rgba(255, 255, 255, 0.28);
      background: var(--surface-2);
    }

    .btn-primary {
      background: linear-gradient(135deg, var(--accent), #ff6b4a);
      border-color: transparent;
      color: #fff;
      box-shadow: 0 6px 20px rgba(255, 77, 79, 0.3);
    }

    .btn-primary:hover {
      background: linear-gradient(135deg, #ff5d5f, #ff7a58);
      border-color: transparent;
    }

    /* Hero */
    .hero {
      display: grid;
      grid-template-columns: 1.25fr 1fr;
      gap: 22px;
      margin-top: 28px;
      align-items: stretch;
    }

    @media (max-width: 900px) {
      .hero { grid-template-columns: 1fr; }
    }

    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 18px;
      padding: 22px;
      backdrop-filter: blur(12px);
    }

    .hero-copy h2 {
      font-size: clamp(1.8rem, 3.2vw, 2.5rem);
      font-weight: 800;
      line-height: 1.12;
      letter-spacing: -0.03em;
      margin-bottom: 12px;
    }

    .gradient-text {
      background: linear-gradient(90deg, #ff6b6b, #ffb347);
      -webkit-background-clip: text;
      background-clip: text;
      color: transparent;
    }

    .hero-copy p {
      color: var(--muted);
      font-size: 0.96rem;
      max-width: 58ch;
      margin-bottom: 18px;
    }

    .tags {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-bottom: 20px;
    }

    .tag {
      font-size: 0.74rem;
      font-weight: 600;
      padding: 5px 10px;
      border-radius: 8px;
      background: rgba(255, 255, 255, 0.05);
      border: 1px solid var(--border);
      color: #d6dce8;
      font-family: var(--mono);
    }

    .hero-cta {
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
    }

    /* Live Radar Canvas Card */
    .radar-card {
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      padding: 16px;
      position: relative;
      overflow: hidden;
    }

    .radar-header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 10px;
      font-size: 0.8rem;
      color: var(--muted);
    }

    .radar-header strong {
      color: var(--text);
      font-weight: 600;
    }

    #radar {
      width: 100%;
      height: 220px;
      border-radius: 12px;
      background: radial-gradient(circle at center, rgba(255, 77, 79, 0.07), rgba(9, 11, 16, 0.95) 75%);
      border: 1px solid var(--border);
      display: block;
    }

    .radar-legend {
      display: flex;
      justify-content: space-between;
      gap: 10px;
      margin-top: 10px;
      font-size: 0.75rem;
      color: var(--muted);
      font-family: var(--mono);
    }

    .legend-dot {
      display: inline-block;
      width: 8px;
      height: 8px;
      border-radius: 50%;
      margin-right: 5px;
      vertical-align: middle;
    }

    /* KPI Grid */
    .section-title {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin: 30px 0 14px;
    }

    .section-title h3 {
      font-size: 1.05rem;
      font-weight: 700;
      letter-spacing: -0.01em;
    }

    .section-title span {
      font-size: 0.78rem;
      color: var(--muted);
      font-family: var(--mono);
    }

    .kpi-grid {
      display: grid;
      grid-template-columns: repeat(4, 1fr);
      gap: 14px;
    }

    @media (max-width: 960px) { .kpi-grid { grid-template-columns: repeat(2, 1fr); } }
    @media (max-width: 520px) { .kpi-grid { grid-template-columns: 1fr; } }

    .kpi {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 18px;
      transition: border-color 0.2s ease;
    }

    .kpi:hover { border-color: var(--border-bright); }

    .kpi-label {
      font-size: 0.76rem;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--muted);
      font-weight: 600;
      margin-bottom: 8px;
    }

    .kpi-value {
      font-size: 1.9rem;
      font-weight: 800;
      letter-spacing: -0.03em;
      font-family: var(--mono);
    }

    .kpi-sub {
      font-size: 0.78rem;
      color: var(--muted);
      margin-top: 6px;
    }

    .ok { color: var(--green); }
    .warn { color: var(--accent-2); }
    .bad { color: var(--accent); }
    .info { color: var(--blue); }

    /* Two-column lower grid */
    .lower-grid {
      display: grid;
      grid-template-columns: 1.15fr 0.85fr;
      gap: 18px;
      margin-top: 14px;
    }

    @media (max-width: 900px) { .lower-grid { grid-template-columns: 1fr; } }

    .endpoint-list {
      display: flex;
      flex-direction: column;
      gap: 8px;
      margin-top: 6px;
    }

    .ep {
      display: flex;
      align-items: center;
      gap: 10px;
      padding: 9px 12px;
      border-radius: 10px;
      background: rgba(255, 255, 255, 0.03);
      border: 1px solid var(--border);
      font-size: 0.82rem;
    }

    .method {
      font-family: var(--mono);
      font-size: 0.68rem;
      font-weight: 700;
      padding: 3px 7px;
      border-radius: 6px;
      min-width: 48px;
      text-align: center;
      letter-spacing: 0.04em;
    }

    .m-post { background: rgba(255, 159, 67, 0.16); color: var(--accent-2); }
    .m-get { background: rgba(79, 172, 254, 0.16); color: var(--blue); }
    .m-ws { background: rgba(167, 139, 250, 0.18); color: var(--purple); }

    .ep code {
      font-family: var(--mono);
      color: #e6ebf5;
      font-size: 0.8rem;
    }

    .ep small {
      margin-left: auto;
      color: var(--muted);
      font-size: 0.74rem;
      white-space: nowrap;
    }

    @media (max-width: 600px) {
      .ep small { display: none; }
    }

    /* Live Terminal */
    .terminal {
      background: #06080c;
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 14px;
      font-family: var(--mono);
      font-size: 0.76rem;
      color: #b7c3d9;
      min-height: 220px;
      max-height: 280px;
      overflow-y: auto;
      white-space: pre-wrap;
      word-break: break-word;
      margin-top: 12px;
    }

    .invariants {
      display: grid;
      grid-template-columns: repeat(2, 1fr);
      gap: 10px;
      margin-top: 10px;
    }

    .inv-box {
      padding: 12px;
      border-radius: 12px;
      background: rgba(46, 213, 115, 0.06);
      border: 1px solid rgba(46, 213, 115, 0.2);
      font-size: 0.78rem;
    }

    .inv-box strong {
      display: block;
      font-family: var(--mono);
      font-size: 1.05rem;
      color: var(--green);
      margin-bottom: 2px;
    }

    footer {
      margin-top: 38px;
      padding-top: 18px;
      border-top: 1px solid var(--border);
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 12px;
      font-size: 0.8rem;
      color: var(--muted);
    }

    footer a {
      color: var(--text);
      text-decoration: none;
    }

    footer a:hover { text-decoration: underline; }
  </style>
</head>
<body>
  <div class="container">
    <header>
      <div class="brand">
        <div class="logo">🍅</div>
        <div>
          <h1>Tomato Live</h1>
          <p>Real-Time Order Dispatch &amp; Live Tracking Backend</p>
        </div>
      </div>
      <div class="nav-actions">
        <span class="pill-status" id="health-pill">
          <span class="dot" id="health-dot"></span>
          <span id="health-text">Connecting...</span>
        </span>
        <a class="btn" href="/health" target="_blank">/health</a>
        <a class="btn" href="https://github.com/sparshee10024/tomato-live" target="_blank" rel="noreferrer">GitHub</a>
        <a class="btn btn-primary" href="/docs">Open API Docs →</a>
      </div>
    </header>

    <section class="hero">
      <div class="card hero-copy">
        <h2>Dispatch at <span class="gradient-text">50,000 orders/day</span> with zero double assignments.</h2>
        <p>
          Queue-driven async worker pool, O(1) spatial grid rider indexing, atomic
          <code>BEGIN IMMEDIATE</code> assignment guards, 30s offer timeouts, HMAC-SHA256
          webhook verification, SSE &amp; WebSocket live ETA streams, and grounded tool-calling AI support.
        </p>
        <div class="tags">
          <span class="tag">FastAPI</span>
          <span class="tag">SQLite WAL</span>
          <span class="tag">Spatial Grid O(1)</span>
          <span class="tag">SSE + WebSocket</span>
          <span class="tag">HMAC-SHA256</span>
          <span class="tag">AI Tool-Calling</span>
          <span class="tag">Route Batching</span>
          <span class="tag">Surge Pricing</span>
          <span class="tag">Rate Limiting</span>
        </div>
        <div class="hero-cta">
          <a class="btn btn-primary" href="/docs">Explore Swagger UI</a>
          <button class="btn" id="btn-refresh">↻ Refresh Telemetry</button>
          <a class="btn" href="/api/metrics/dispatch" target="_blank">Dispatch Metrics JSON</a>
        </div>
      </div>

      <div class="card radar-card">
        <div class="radar-header">
          <strong>Live Spatial Dispatch Radar</strong>
          <span id="radar-caption">grid 0.01° · 60s TTL</span>
        </div>
        <canvas id="radar" width="520" height="240"></canvas>
        <div class="radar-legend">
          <span><span class="legend-dot" style="background:#ff4d4f"></span>Restaurant</span>
          <span><span class="legend-dot" style="background:#2ed573"></span>Online Rider</span>
          <span><span class="legend-dot" style="background:#4facfe"></span>Live Route / ETA</span>
        </div>
      </div>
    </section>

    <div class="section-title">
      <h3>Live System Telemetry</h3>
      <span id="last-updated">polling every 3s</span>
    </div>

    <section class="kpi-grid">
      <div class="kpi">
        <div class="kpi-label">Online Riders</div>
        <div class="kpi-value ok" id="kpi-online">--</div>
        <div class="kpi-sub" id="kpi-online-sub">tracked: -- · offline: --</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Total Assignments</div>
        <div class="kpi-value info" id="kpi-assignments">--</div>
        <div class="kpi-sub" id="kpi-assignments-sub">offers created: -- · batched: --</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Surge Multiplier</div>
        <div class="kpi-value warn" id="kpi-surge">--</div>
        <div class="kpi-sub" id="kpi-surge-sub">level: -- · ratio: --</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Location Pings</div>
        <div class="kpi-value" id="kpi-pings">--</div>
        <div class="kpi-sub" id="kpi-pings-sub">active cells: -- · pending jobs: --</div>
      </div>
    </section>

    <section class="lower-grid">
      <div class="card">
        <div class="section-title" style="margin-top:0">
          <h3>Core API Contract</h3>
          <span>JWT RBAC + OpenAPI</span>
        </div>
        <div class="endpoint-list">
          <div class="ep"><span class="method m-post">POST</span><code>/api/orders</code><small>Idempotent creation</small></div>
          <div class="ep"><span class="method m-post">POST</span><code>/api/orders/:id/status</code><small>Strict state machine</small></div>
          <div class="ep"><span class="method m-get">GET</span><code>/api/orders/:id</code><small>Order + live ETA</small></div>
          <div class="ep"><span class="method m-get">GET</span><code>/api/orders/:id/track</code><small>SSE live stream</small></div>
          <div class="ep"><span class="method m-ws">WS</span><code>/ws/orders/:id/track</code><small>WebSocket mirror</small></div>
          <div class="ep"><span class="method m-post">POST</span><code>/api/riders/:id/location</code><small>5s GPS ingestion</small></div>
          <div class="ep"><span class="method m-get">GET</span><code>/api/riders/:id/offers</code><small>Active rider offers</small></div>
          <div class="ep"><span class="method m-post">POST</span><code>/api/riders/:id/offers/:oid/accept</code><small>Atomic assignment</small></div>
          <div class="ep"><span class="method m-post">POST</span><code>/api/payments/webhook</code><small>HMAC-SHA256 verified</small></div>
          <div class="ep"><span class="method m-post">POST</span><code>/api/support/ask</code><small>Grounded AI support</small></div>
        </div>
      </div>

      <div class="card">
        <div class="section-title" style="margin-top:0">
          <h3>Safety Invariants</h3>
          <span>DB-enforced</span>
        </div>
        <div class="invariants">
          <div class="inv-box">
            <strong id="inv-double">0</strong>
            Double Assignments
          </div>
          <div class="inv-box">
            <strong id="inv-cap">0</strong>
            Over-Capacity Riders
          </div>
          <div class="inv-box">
            <strong id="inv-eval">ON</strong>
            Eval Hooks Flag
          </div>
          <div class="inv-box">
            <strong id="inv-expired">0</strong>
            Expired Offers Swept
          </div>
        </div>

        <div class="section-title" style="margin-top:20px;margin-bottom:6px">
          <h3>Live Health Payload</h3>
          <span>GET /health &amp; /api/metrics/dispatch</span>
        </div>
        <div class="terminal" id="live-json">Loading live metrics...</div>
      </div>
    </section>

    <footer>
      <span>Tomato Live · India AI Open Round 2 Backend Submission</span>
      <span>
        <a href="/docs">OpenAPI Docs</a> ·
        <a href="/redoc">ReDoc</a> ·
        <a href="/api/metrics/surge">Surge JSON</a> ·
        <a href="https://github.com/sparshee10024/tomato-live" target="_blank" rel="noreferrer">Source Code</a>
      </span>
    </footer>
  </div>

  <script>
    const fmt = (n) => (n === null || n === undefined ? '--' : Number(n).toLocaleString());

    async function refreshTelemetry() {
      try {
        const [hRes, dRes] = await Promise.all([
          fetch('/health'),
          fetch('/api/metrics/dispatch'),
        ]);
        const health = await hRes.json();
        const metrics = await dRes.json();

        const isHealthy = health.status === 'healthy';
        document.getElementById('health-text').textContent = isHealthy ? 'All Systems Healthy' : 'Degraded';
        document.getElementById('health-dot').style.background = isHealthy ? '#2ed573' : '#ff4d4f';

        const loc = metrics.locations || {};
        const surge = metrics.surge || {};
        const disp = metrics.dispatch || {};
        const inv = metrics.invariants || {};
        const queues = metrics.queues || {};

        document.getElementById('kpi-online').textContent = fmt(loc.online_riders);
        document.getElementById('kpi-online-sub').textContent =
          `tracked: ${fmt(loc.tracked_riders)} · offline: ${fmt(loc.offline_riders)}`;

        document.getElementById('kpi-assignments').textContent = fmt(inv.total_assignments);
        document.getElementById('kpi-assignments-sub').textContent =
          `offers created: ${fmt(disp.offers_created)} · batched: ${fmt(disp.batched_assignments)}`;

        const mult = surge.surge_multiplier ?? 1.0;
        const surgeEl = document.getElementById('kpi-surge');
        surgeEl.textContent = `${Number(mult).toFixed(2)}×`;
        surgeEl.className = 'kpi-value ' + (mult >= 1.75 ? 'bad' : mult >= 1.25 ? 'warn' : 'ok');
        document.getElementById('kpi-surge-sub').textContent =
          `level: ${surge.surge_level || 'NORMAL'} · ratio: ${surge.demand_supply_ratio ?? 0}`;

        document.getElementById('kpi-pings').textContent = fmt(loc.total_pings);
        document.getElementById('kpi-pings-sub').textContent =
          `cells: ${fmt(loc.active_grid_cells)} · pending jobs: ${fmt(queues.pending_dispatch_jobs)}`;

        document.getElementById('inv-double').textContent = fmt(inv.double_assignments);
        document.getElementById('inv-cap').textContent = fmt(inv.over_capacity_riders);
        document.getElementById('inv-eval').textContent = health.eval_hooks_enabled ? 'ON' : 'OFF';
        document.getElementById('inv-expired').textContent = fmt(disp.offers_expired);

        document.getElementById('live-json').textContent = JSON.stringify({
          status: health.status,
          surge_multiplier: mult,
          invariants: inv,
          queues,
          dispatch: disp,
          locations: loc,
        }, null, 2);

        const ts = new Date().toLocaleTimeString();
        document.getElementById('last-updated').textContent = `updated ${ts}`;
      } catch (err) {
        document.getElementById('health-text').textContent = 'Offline';
        document.getElementById('health-dot').style.background = '#ff4d4f';
        document.getElementById('live-json').textContent = `Error fetching telemetry: ${err}`;
      }
    }

    // Animated Spatial Dispatch Radar visualization
    const canvas = document.getElementById('radar');
    const ctx = canvas.getContext('2d');
    const riders = Array.from({ length: 12 }, (_, i) => {
      const angle = (i / 12) * Math.PI * 2 + Math.random() * 0.4;
      const dist = 42 + Math.random() * 68;
      return {
        angle,
        dist,
        speed: (0.003 + Math.random() * 0.005) * (i % 2 === 0 ? 1 : -1),
        radialSpeed: (Math.random() - 0.5) * 0.12,
        active: i < 3,
      };
    });
    let sweep = 0;

    function drawRadar() {
      const w = canvas.width;
      const h = canvas.height;
      const cx = w / 2;
      const cy = h / 2;

      ctx.clearRect(0, 0, w, h);

      // Subtle spatial grid lines
      ctx.strokeStyle = 'rgba(255,255,255,0.045)';
      ctx.lineWidth = 1;
      for (let x = 0; x < w; x += 40) {
        ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, h); ctx.stroke();
      }
      for (let y = 0; y < h; y += 40) {
        ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke();
      }

      // Expanding dispatch rings
      [42, 78, 114].forEach((r) => {
        ctx.beginPath();
        ctx.arc(cx, cy, r, 0, Math.PI * 2);
        ctx.strokeStyle = 'rgba(255, 77, 79, 0.16)';
        ctx.lineWidth = 1;
        ctx.stroke();
      });

      // Radar sweep wedge
      sweep += 0.022;
      const grad = ctx.createRadialGradient(cx, cy, 2, cx, cy, 118);
      grad.addColorStop(0, 'rgba(255, 159, 67, 0.25)');
      grad.addColorStop(1, 'rgba(255, 77, 79, 0.0)');
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.arc(cx, cy, 118, sweep, sweep + 0.55);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();

      // Riders + active routes
      riders.forEach((r) => {
        r.angle += r.speed;
        r.dist += r.radialSpeed;
        if (r.dist < 32 || r.dist > 106) r.radialSpeed *= -1;
        const rx = cx + Math.cos(r.angle) * r.dist;
        const ry = cy + Math.sin(r.angle) * r.dist;

        if (r.active) {
          ctx.beginPath();
          ctx.setLineDash([4, 4]);
          ctx.moveTo(cx, cy);
          ctx.lineTo(rx, ry);
          ctx.strokeStyle = 'rgba(79, 172, 254, 0.65)';
          ctx.lineWidth = 1.5;
          ctx.stroke();
          ctx.setLineDash([]);
        }

        ctx.beginPath();
        ctx.arc(rx, ry, r.active ? 5 : 3.5, 0, Math.PI * 2);
        ctx.fillStyle = r.active ? '#4facfe' : '#2ed573';
        ctx.shadowColor = r.active ? '#4facfe' : '#2ed573';
        ctx.shadowBlur = 10;
        ctx.fill();
        ctx.shadowBlur = 0;
      });

      // Center Restaurant node
      const pulse = 7 + Math.sin(sweep * 3) * 2.2;
      ctx.beginPath();
      ctx.arc(cx, cy, pulse + 4, 0, Math.PI * 2);
      ctx.fillStyle = 'rgba(255, 77, 79, 0.22)';
      ctx.fill();
      ctx.beginPath();
      ctx.arc(cx, cy, 6.5, 0, Math.PI * 2);
      ctx.fillStyle = '#ff4d4f';
      ctx.fill();

      requestAnimationFrame(drawRadar);
    }

    document.getElementById('btn-refresh').addEventListener('click', refreshTelemetry);
    refreshTelemetry();
    setInterval(refreshTelemetry, 3000);
    drawRadar();
  </script>
</body>
</html>
"""
