import React, {useEffect, useState} from 'react';
import {Activity, ShieldCheck, RadioTower, BrainCircuit, Power, RefreshCw, AlertTriangle, Bot, Globe, LockKeyhole, SlidersHorizontal} from 'lucide-react';

const API='http://127.0.0.1:8000';
export default function App(){
  const [status,setStatus]=useState({});
  const [account,setAccount]=useState({});
  const [orders,setOrders]=useState([]);
  const [candidates,setCandidates]=useState([]);
  const [ticks,setTicks]=useState({});
  const [context,setContext]=useState('');
  const [research,setResearch]=useState('');
  const [settings,setSettings]=useState(null);
  const [limitsForm,setLimitsForm]=useState(null);
  const [limitsDirty,setLimitsDirty]=useState(false);
  const [realConfirm,setRealConfirm]=useState(false);
  const [realPhrase,setRealPhrase]=useState('');
  const [auto,setAuto]=useState(false);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  const [notice,setNotice]=useState('');
  const [audit,setAudit]=useState([]);
  const [theme,setTheme]=useState(()=>localStorage.getItem('nse-theme')||'dark');
  async function call(path,method='GET',body){
    const r=await fetch(API+path,{method,headers:{'Content-Type':'application/json'},...(body?{body:JSON.stringify(body)}:{})});
    const j=await r.json();
    if(!r.ok){
      const d=j.detail;
      let msg='Request failed';
      if(typeof d==='string') msg=d;
      else if(Array.isArray(d)) msg=d.map(x=>x.msg?.replace(/^Value error, /,'')||String(x)).join(' ');
      else if(d&&typeof d==='object') msg=[d.message,...(d.blockers||[])].filter(Boolean).join(' ');
      throw Error(msg);
    }
    return j;
  }
  async function refresh(){
    try{
      const [s,a,o,m,i,ev,cs,st]=await Promise.all([
        call('/api/status'),call('/api/account'),call('/api/orders'),call('/api/market/latest'),call('/api/intelligence/latest'),call('/api/audit/events?limit=30'),call('/api/candidates'),call('/api/settings')
      ]);
      setStatus(s);setAccount(a);setOrders(o);setTicks(m.ticks||{});setResearch(i.brief||'');setAudit(ev||[]);setCandidates(cs||[]);setSettings(st);
      setAuto(!!s.autonomous_mode);
    }catch(e){setError('Backend not reachable. Start FastAPI on port 8000.')}
  }
  useEffect(()=>{document.documentElement.dataset.theme=theme;localStorage.setItem('nse-theme',theme)},[theme]);
  useEffect(()=>{refresh();const t=setInterval(refresh,2500);return()=>clearInterval(t)},[]);
  // Keep the form in sync with the server unless the user is mid-edit.
  useEffect(()=>{if(settings&&!limitsDirty)setLimitsForm({...settings.risk_limits})},[settings,limitsDirty]);
  async function startBot(){
    setBusy(true);setError('');setNotice('');
    try{
      const r=await call('/api/bot','POST',{enabled:true});
      setNotice(r.message);
      await refresh();
    }catch(e){setError(e.message)}finally{setBusy(false)}
  }
  async function stopBot(){
    setBusy(true);try{await call('/api/bot','POST',{enabled:false});setAuto(false);setNotice('Bot stopped. Autonomous permission revoked.');await refresh()}catch(e){setError(e.message)}finally{setBusy(false)}
  }
  async function kill(){
    try{await call('/api/kill-switch','POST',{});setAuto(false);setNotice('Kill switch engaged. New orders blocked immediately.');await refresh()}catch(e){setError(e.message)}
  }
  async function refreshIntelligence(){
    setBusy(true);setError('');setNotice('Refreshing global geopolitical and market intelligence…');
    try{
      const r=await call('/api/intelligence/refresh','POST',{extra_context:context});
      setResearch(r.brief);setNotice('Global intelligence updated. Check market-feed status before expecting READY.');await refresh();
    }catch(e){setError(e.message)}finally{setBusy(false)}
  }
  async function connectFeed(){
    setBusy(true);setError('');
    try{
      await call('/api/market/connect','POST',{instrument_keys:['NSE_INDEX|Nifty 50','NSE_INDEX|Nifty Bank']});
      setNotice('Market feed connection requested. Waiting for fresh ticks.');
    }catch(e){setError(e.message)}finally{setBusy(false)}
  }
  async function decideCandidate(id,decision){
    try{await call(`/api/candidates/${id}/decision`,'POST',{decision,reason:decision==='REJECTED'?'Rejected from dashboard':'Approved from dashboard'});setNotice(`Candidate ${id}: ${decision}`);await refresh()}catch(e){setError(e.message)}
  }
  async function resetDailyLock(){
    setError('');setNotice('');
    try{const r=await call('/api/daily-lock/reset','POST',{});setNotice(r.reset?'Daily loss lock reset. Cumulative P&L retained; re-enable autonomy explicitly.':r.message);await refresh()}catch(e){setError(e.message)}
  }
  async function setTradingMode(mode){
    setError('');setNotice('');setBusy(true);
    try{const r=await call('/api/trading-mode','POST',{mode});setAuto(r.trading_mode==='FULL_AUTO');setNotice(r.message);await refresh()}
    catch(e){setError(e.message)}finally{setBusy(false)}
  }
  async function setExecutionMode(mode){
    setError('');setNotice('');setBusy(true);
    try{
      const r=await call('/api/execution-mode','POST',{mode,confirmation:mode==='REAL'?realPhrase:''});
      setNotice(r.message);setRealConfirm(false);setRealPhrase('');await refresh();
    }catch(e){setError(e.message)}finally{setBusy(false)}
  }
  async function saveLimits(){
    setError('');setNotice('');setBusy(true);
    try{
      const r=await call('/api/settings/risk-limits','PUT',{
        max_risk_per_trade:Number(limitsForm.max_risk_per_trade),
        max_trades_per_day:Number(limitsForm.max_trades_per_day),
        max_daily_loss:Number(limitsForm.max_daily_loss)});
      setNotice(r.message);setLimitsDirty(false);await refresh();
    }catch(e){setError(e.message)}finally{setBusy(false)}
  }
  function editLimit(k,v){setLimitsDirty(true);setLimitsForm(f=>({...f,[k]:v}))}
  const tickRows=Object.entries(ticks).map(([symbol,v])=>({symbol,ltp:v.ltp,received:v.received_at}));
  const ready=status.readiness?.ready;
  const execMode=settings?.execution_mode||'PAPER';
  const tradingMode=settings?.trading_mode||'SEMI_AUTO';
  const realGate=settings?.real_mode||{};
  const ceil=settings?.ceilings||{};
  return <div className="shell">
    <header><div><div className="eyebrow">LOCAL TRADING TERMINAL · LIVE INTELLIGENCE · PAPER EXECUTION</div><h1>NSE AI Trading Desk</h1><p>Global research · Market data · Approval controls · Risk management</p></div><div className="header-right"><button className="secondary" onClick={()=>setTheme(theme==='dark'?'light':'dark')}>{theme==='dark'?'☀ Light mode':'☾ Dark mode'}</button><span className={'pill '+(execMode==='REAL'?'red':'green')}>{execMode==='REAL'?'REAL MODE · LIVE EXECUTION NOT AVAILABLE':'PAPER MONEY'}</span><span className="pill green">LIVE ORDERS DISABLED</span><span className={'pill '+(ready?'green':'amber')}>{status.readiness?.status||'CHECKING'}</span></div></header>
    {error&&<div className="error"><AlertTriangle size={16}/>{error}</div>}
    {notice&&<div className="notice">{notice}</div>}
    {execMode==='REAL'&&<div className="error"><AlertTriangle size={16}/>Real-money mode is selected, but live order execution is not implemented in this build. No orders (paper or real) will be placed until you switch back to Paper.</div>}
    <section className="stats">
      <Metric title="Starting capital" value={'₹'+(account.starting_capital||20000).toLocaleString('en-IN')}/>
      <Metric title="Daily P&L (incl. open)" value={'₹'+(account.daily_pnl||0).toLocaleString('en-IN')}/>
      <Metric title="Open positions" value={account.open_positions??0}/>
      <Metric title="Daily orders" value={account.orders_today??0}/>
    </section>
    <section className="panel mode-panel">
      <div className="panel-title"><SlidersHorizontal/> Trading controls</div>
      <div className="mode-grid">
        <div>
          <b>Automation</b>
          <div className="segmented">
            <button className={tradingMode==='SEMI_AUTO'?'active':''} disabled={busy||tradingMode==='SEMI_AUTO'} onClick={()=>setTradingMode('SEMI_AUTO')}>Semi-automated</button>
            <button className={tradingMode==='FULL_AUTO'?'active':''} disabled={busy||tradingMode==='FULL_AUTO'||!status.bot_enabled||!ready} onClick={()=>setTradingMode('FULL_AUTO')}>Fully automated</button>
          </div>
          <p className="muted small">{tradingMode==='SEMI_AUTO'?'Each trade candidate waits for your Approve/Reject.':'Entries are allowed without per-candidate approval, within the limits below. Daily loss allowance = your daily loss cap.'}{tradingMode==='SEMI_AUTO'&&(!status.bot_enabled||!ready)?' Fully automated needs the bot ON and READY.':''}</p>
        </div>
        <div>
          <b>Money</b>
          <div className="segmented">
            <button className={execMode==='PAPER'?'active':''} disabled={busy||execMode==='PAPER'} onClick={()=>setExecutionMode('PAPER')}>Paper</button>
            <button className={execMode==='REAL'?'active danger-seg':''} disabled={busy||execMode==='REAL'} onClick={()=>setRealConfirm(true)}>Real</button>
          </div>
          {execMode==='REAL'
            ?<p className="muted small red">Real selected. Live execution is not available yet, so nothing will trade.</p>
            :realGate.gates_pass
              ?<p className="muted small">Safety gates pass. Selecting Real still will not place live orders: live execution is not implemented yet.</p>
              :<p className="muted small">Real money is blocked by safety gates: {(realGate.blockers||[]).join(' ')||'checking…'} Live execution is also not implemented yet.</p>}
        </div>
      </div>
      {realConfirm&&execMode!=='REAL'&&<div className="confirm-box">
        <b>Switch to real money?</b>
        {!realGate.gates_pass&&<div className="error"><AlertTriangle size={16}/>Blocked: {(realGate.blockers||[]).join(' ')}</div>}
        <p className="muted small">Live order execution is not implemented in this build, so no real orders will be placed even if you confirm. Paper orders are also paused while Real is selected. To confirm, type: <code>{realGate.confirmation_phrase}</code></p>
        <input value={realPhrase} onChange={e=>setRealPhrase(e.target.value)} placeholder="Type the confirmation phrase" disabled={!realGate.gates_pass}/>
        <div className="actions"><button className="danger" disabled={busy||!realGate.gates_pass||realPhrase.trim()!==realGate.confirmation_phrase} onClick={()=>setExecutionMode('REAL')}>Confirm real money</button><button className="secondary" onClick={()=>{setRealConfirm(false);setRealPhrase('')}}>Cancel</button></div>
      </div>}
      <div className="limits-form">
        <label>Risk per trade (₹)<input type="number" min="1" step="1" max={ceil.max_risk_per_trade} value={limitsForm?.max_risk_per_trade??''} onChange={e=>editLimit('max_risk_per_trade',e.target.value)}/><span className="muted small">Max ₹{ceil.max_risk_per_trade??'—'}</span></label>
        <label>Trades per day<input type="number" min="1" step="1" max={ceil.max_trades_per_day} value={limitsForm?.max_trades_per_day??''} onChange={e=>editLimit('max_trades_per_day',e.target.value)}/><span className="muted small">Max {ceil.max_trades_per_day??'—'}</span></label>
        <label>Daily loss cap (₹)<input type="number" min="1" step="1" max={ceil.max_daily_loss} value={limitsForm?.max_daily_loss??''} onChange={e=>editLimit('max_daily_loss',e.target.value)}/><span className="muted small">Max ₹{ceil.max_daily_loss??'—'}</span></label>
        <div className="actions"><button onClick={saveLimits} disabled={busy||!limitsDirty}>Save limits</button>{limitsDirty&&<button className="secondary" onClick={()=>setLimitsDirty(false)}>Discard</button>}</div>
      </div>
      <p className="muted small">The server checks every limit against its ceiling (set in your local .env) and records each change in the audit ledger. In fully automated mode limits can only be tightened; switch to semi-automated to raise them.</p>
    </section>
    <section className="panel control-panel">
      <div className="panel-title"><Bot/> Bot master control</div>
      <div className="control-row">
        <div><b>Bot power</b><p className="muted">Independent of manual or autonomous mode. Turning OFF revokes autonomous permission.</p></div>
        <div className="actions"><button onClick={startBot} disabled={busy||status.bot_enabled}> <Power size={14}/> Start bot</button><button className="secondary" onClick={stopBot} disabled={busy||!status.bot_enabled}>Stop bot</button></div>
      </div>
      <div className="readiness">
        <div className={'ready-dot '+(ready?'on':'')}></div>
        <div><b>System status: {ready?'READY':status.bot_enabled?'STARTING – checks pending':'STOPPED'}</b><p className="muted">READY requires bot ON, fresh market feed, refreshed global intelligence and kill switch released.</p></div>
      </div>
      <div className="checks">
        {Object.entries(status.readiness?.checks||{}).map(([k,v])=><span className={'check '+(v?'ok':'pending')} key={k}>{v?'✓':'○'} {k.replaceAll('_',' ')}</span>)}
      </div>
    </section>
    <section className="grid">
      <div className="panel"><div className="panel-title"><RadioTower/> NSE market feed <button onClick={connectFeed} disabled={busy}>Connect feed</button></div><p className="muted">Upstox V3 stream. READY requires fresh incoming ticks. Subscription permissions and valid instrument keys apply.</p>
        <table><thead><tr><th>Instrument key</th><th>Last price</th><th>Received (UTC)</th></tr></thead><tbody>{tickRows.length?tickRows.map(x=><tr key={x.symbol}><td>{x.symbol}</td><td>{x.ltp}</td><td>{x.received}</td></tr>):<tr><td colSpan="3">No ticks received yet</td></tr>}</tbody></table>
      </div>
      <div className="panel"><div className="panel-title"><ShieldCheck/> Safety controls <button className="danger" onClick={kill}><Power size={14}/> Kill switch</button></div>
        <div className="kv"><span>Execution mode</span><b className={execMode==='REAL'?'red':''}>{execMode==='REAL'?'Real (live execution not available)':'Paper'}</b></div><div className="kv"><span>Live orders</span><b className="red">Disabled</b></div><div className="kv"><span>Kill switch</span><b>{status.kill_switch?'ACTIVE':'Released'}</b></div><div className="kv"><span>AI configured</span><b>{status.ai_configured?'Yes':'API key missing'}</b></div><div className="kv"><span>Global intelligence</span><b>{status.intelligence_status||'Not refreshed'}</b></div>
      </div>
    </section>
    <section className="panel autonomy">
      <div className="panel-title"><LockKeyhole/> Trading authority</div>
      <div className="control-row">
        <div><b>Fully autonomous paper mode</b><p className="muted">Switch it with the Automation control above. It requires the bot to be READY and uses your daily loss cap (₹{settings?.risk_limits?.max_daily_loss??'—'}). Reaching it locks autonomous entries until you reset the daily lock. The emergency kill switch remains independent.</p></div>
        <span className={'pill '+(auto?'green':'amber')}>{auto?'AUTONOMOUS ON':'AUTONOMOUS OFF'}</span>
      </div>
      <div className="control-row lock-row"><div><b>Daily loss lock: {status.daily_loss_lock?'ACTIVE':'Clear'}</b><p className="muted small">Reset establishes a fresh allowance baseline from current P&amp;L. It never erases the day's cumulative P&amp;L and does not re-enable autonomy.</p></div><button className="secondary" onClick={resetDailyLock} disabled={!status.daily_loss_lock}>Reset daily lock</button></div><p className="muted small">The current release adds durable audit records and the daily-lock reset control. Full autonomous strategy scheduling and live broker execution remain disabled pending implementation and verification.</p>
    </section>
    <section className="panel research"><div className="panel-title"><Globe/> Global geopolitics & market intelligence <button onClick={refreshIntelligence} disabled={busy}>Refresh intelligence</button></div>
      <p className="muted">Coverage includes all material geopolitical flashpoints, wars, sanctions, shipping routes, oil, gas, metals, commodities, global macro, central banks and direct/indirect sector transmission to Indian markets. Refresh before the session and whenever a major event breaks.</p>
      <textarea value={context} onChange={e=>setContext(e.target.value)} placeholder="Optional: add context, watchlist, or specific concerns…" rows="3"/>
      {research?<pre className="research-output">{research}</pre>:<p className="muted">No global intelligence brief yet. Refresh to establish the news-readiness check.</p>}
      <div className="muted small">Last refresh: {status.readiness?.intelligence_last_update||'Never'} · Freshness window: 60 minutes</div>
    </section>
    <section className="panel"><div className="panel-title"><Activity/> Order book <button onClick={refresh}><RefreshCw size={14}/> Refresh</button></div><table><thead><tr><th>Signal</th><th>Symbol</th><th>Side</th><th>Entry</th><th>SL</th><th>Target</th><th>Qty</th><th>Status</th></tr></thead><tbody>{orders.length?orders.map((o,i)=><tr key={o.signal_id||i}><td>{o.signal_id}</td><td>{o.symbol}</td><td>{o.side}</td><td>{o.entry}</td><td>{o.stop_loss}</td><td>{o.target}</td><td>{o.quantity}</td><td>{o.status}</td></tr>):<tr><td colSpan="8">No orders yet</td></tr>}</tbody></table></section>
    <section className="panel"><div className="panel-title"><BrainCircuit/> Trade candidates & confidence</div><p className="muted small">Every candidate is retained in the audit ledger with its suggested entry, stop-loss, target, confidence, rationale and review evidence. Dashboard decisions do not place orders.</p><table><thead><tr><th>Candidate</th><th>Side</th><th>Entry</th><th>Stop-loss</th><th>Target</th><th>Confidence</th><th>Status</th><th>Decision</th></tr></thead><tbody>{candidates.length?candidates.map(c=><tr key={c.candidate_id}><td>{c.symbol}<div className="muted small">{c.candidate_id}</div></td><td>{c.side}</td><td>{c.entry}</td><td>{c.stop_loss}</td><td>{c.target}</td><td>{c.confidence}/100</td><td>{c.status}</td><td>{c.status==='PENDING'?<div className="actions"><button onClick={()=>decideCandidate(c.candidate_id,'APPROVED')}>Approve</button><button className="secondary" onClick={()=>decideCandidate(c.candidate_id,'REJECTED')}>Reject</button></div>:'—'}</td></tr>):<tr><td colSpan="8">No candidates received. Candidate generation is not yet automated in this release.</td></tr>}</tbody></table></section>
    <section className="panel"><div className="panel-title"><Activity/> Immutable audit ledger <button className="secondary" onClick={async()=>{try{const v=await call('/api/audit/verify');setNotice(v.valid?`Audit chain verified: ${v.verified_events} events.`:`Audit chain integrity failure at sequence ${v.failed_seq}.`)}catch(e){setError(e.message)}}}>Verify chain</button></div><p className="muted small">Append-only SQLite event log with SHA-256 hash chaining. API actions, trade candidates, decisions, order events and safety controls are timestamped.</p><table><thead><tr><th>Time (UTC)</th><th>Event</th><th>Entity</th><th>Hash</th></tr></thead><tbody>{audit.length?audit.map(e=><tr key={e.event_id}><td>{e.occurred_at}</td><td>{e.event_type}</td><td>{e.entity_id||'—'}</td><td>{e.event_hash?.slice(0,14)}…</td></tr>):<tr><td colSpan="4">No audit events yet</td></tr>}</tbody></table></section><footer>Development release v2.0 · {execMode==='REAL'?'Real mode selected (no live execution)':'Paper mode'} · Live execution disabled · Not production-cleared.</footer>
  </div>
}
function Metric({title,value}){return <div className="metric"><span>{title}</span><strong>{value}</strong></div>}
