import React,{useEffect,useState,useMemo} from 'react';
import {Activity,ShieldCheck,RadioTower,BrainCircuit,Power,RefreshCw,AlertTriangle,Bot,Globe,LockKeyhole,Settings,FlaskConical,X,Filter} from 'lucide-react';

const API='http://127.0.0.1:8000';
const TABS=[
  {id:'dashboard',label:'Dashboard'},
  {id:'trades',label:'Trades'},
  {id:'suggestions',label:'Suggested Trades'},
  {id:'audit',label:'Audit Ledger'},
];

export default function App(){
  const [tab,setTab]=useState('dashboard');
  const [status,setStatus]=useState({});
  const [account,setAccount]=useState({});
  const [orders,setOrders]=useState([]);
  const [candidates,setCandidates]=useState([]);
  const [ticks,setTicks]=useState({});
  const [context,setContext]=useState('');
  const [research,setResearch]=useState('');
  const [lossLimit,setLossLimit]=useState('');
  const [auto,setAuto]=useState(false);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  const [notice,setNotice]=useState('');
  const [audit,setAudit]=useState([]);
  const [theme,setTheme]=useState(()=>localStorage.getItem('nse-theme')||'dark');
  const [cfg,setCfg]=useState({});
  const [cfgEdit,setCfgEdit]=useState({});
  const [settings,setSettings]=useState(null);

  // Execution mode
  const [execMode,setExecMode]=useState('PAPER');
  const [liveModeModal,setLiveModeModal]=useState(false);
  const [liveConfirm,setLiveConfirm]=useState('');

  // Operating mode
  const [fullLossLimit,setFullLossLimit]=useState('');

  // Multi-asset research
  const [resAssetClass,setResAssetClass]=useState('both');
  const [resRegion,setResRegion]=useState('');
  const [resInstruments,setResInstruments]=useState('');
  const [resHorizon,setResHorizon]=useState('intraday');
  const [resQuestion,setResQuestion]=useState('');
  const [resOutput,setResOutput]=useState('');
  const [resBusy,setResBusy]=useState(false);

  // Suggestion filters
  const [sfSymbol,setSfSymbol]=useState('');
  const [sfStatus,setSfStatus]=useState('');
  const [sfSide,setSfSide]=useState('');
  const [sfConfMin,setSfConfMin]=useState('');
  const [sfDate,setSfDate]=useState('');

  // Audit filters
  const [afText,setAfText]=useState('');
  const [afType,setAfType]=useState('');
  const [afDate,setAfDate]=useState('');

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
      const [s,a,o,m,i,ev,cs]=await Promise.all([
        call('/api/status'),call('/api/account'),call('/api/orders'),call('/api/market/latest'),
        call('/api/intelligence/latest'),call('/api/audit/events?limit=100'),call('/api/candidates')
      ]);
      setStatus(s);setAccount(a);setOrders(o);setTicks(m.ticks||{});
      setResearch(i.brief||'');setAudit(ev||[]);setCandidates(cs||[]);
      setAuto(!!s.autonomous_mode);
      setExecMode(s.execution_mode||'PAPER');
      call('/api/settings').then(setSettings).catch(()=>{});
      setError('');
    }catch(e){setError('Backend not reachable. Start FastAPI on port 8000.')}
  }
  async function loadConfig(){
    try{const c=await call('/api/config');setCfg(c);setCfgEdit(c);}catch(e){}
  }
  useEffect(()=>{document.documentElement.dataset.theme=theme;localStorage.setItem('nse-theme',theme)},[theme]);
  useEffect(()=>{refresh();loadConfig();const t=setInterval(refresh,2500);return()=>clearInterval(t)},[]);

  async function startBot(){
    setBusy(true);setError('');setNotice('');
    try{const r=await call('/api/bot','POST',{enabled:true});setNotice(r.message);await refresh();}
    catch(e){setError(e.message)}finally{setBusy(false)}
  }
  async function stopBot(){
    setBusy(true);
    try{await call('/api/bot','POST',{enabled:false});setAuto(false);setNotice('Agent stopped. Autonomous permission revoked.');await refresh();}
    catch(e){setError(e.message)}finally{setBusy(false)}
  }
  async function kill(){
    try{await call('/api/kill-switch','POST',{});setAuto(false);setNotice('Kill switch engaged. All new order submissions blocked.');await refresh();}
    catch(e){setError(e.message)}
  }
  async function releaseKillSwitch(){
    try{const r=await call('/api/kill-switch/reset','POST',{});setNotice(r.message);await refresh();}
    catch(e){setError(e.message)}
  }
  async function refreshIntelligence(){
    setBusy(true);setError('');setNotice('Refreshing global geopolitical and market intelligence…');
    try{const r=await call('/api/intelligence/refresh','POST',{extra_context:context});setResearch(r.brief);setNotice('Global intelligence updated.');await refresh();}
    catch(e){setError(e.message)}finally{setBusy(false)}
  }
  async function connectFeed(){
    setBusy(true);setError('');
    try{await call('/api/market/connect','POST',{instrument_keys:['NSE_INDEX|Nifty 50','NSE_INDEX|Nifty Bank']});setNotice('Market feed connection requested.');}
    catch(e){setError(e.message)}finally{setBusy(false)}
  }
  async function decideCandidate(id,decision){
    try{await call(`/api/candidates/${id}/decision`,'POST',{decision,reason:decision==='REJECTED'?'Rejected from dashboard':'Approved from dashboard'});setNotice(`Candidate ${id}: ${decision}`);await refresh();}
    catch(e){setError(e.message)}
  }
  async function resetDailyLock(){
    setError('');setNotice('');
    try{const r=await call('/api/daily-lock/reset','POST',{});setNotice(r.reset?'Daily loss lock reset. Cumulative P&L retained; re-enable autonomy explicitly.':r.message);await refresh();}
    catch(e){setError(e.message)}
  }
  async function setAutonomy(enabled){
    setError('');setNotice('');
    try{const r=await call('/api/autonomy','POST',{enabled,max_daily_loss:enabled?Number(lossLimit):null});setAuto(!!r.autonomous_mode);setNotice(r.message);await refresh();}
    catch(e){setError(e.message)}
  }
  async function saveConfig(){
    setBusy(true);setError('');setNotice('');
    try{
      const payload={};
      if(cfgEdit.starting_capital!=null) payload.starting_capital=Number(cfgEdit.starting_capital);
      if(cfgEdit.max_risk_per_trade!=null) payload.max_risk_per_trade=Number(cfgEdit.max_risk_per_trade);
      if(cfgEdit.max_trades_per_day!=null) payload.max_trades_per_day=parseInt(cfgEdit.max_trades_per_day);
      if(cfgEdit.max_daily_loss!=null) payload.max_daily_loss=Number(cfgEdit.max_daily_loss);
      if(cfgEdit.max_open_positions!=null) payload.max_open_positions=parseInt(cfgEdit.max_open_positions);
      const updated=await call('/api/config','PATCH',payload);
      setCfg(updated);setCfgEdit(updated);
      setNotice('Configuration updated. Risk limits are enforced immediately on every new order.');
      await refresh();
    }catch(e){setError(e.message)}finally{setBusy(false)}
  }
  function resetConfigEdit(){setCfgEdit({...cfg});}

  async function applyOperatingMode(mode){
    setError('');setNotice('');setBusy(true);
    try{
      const r=await call('/api/bot/mode','POST',{mode,max_daily_loss:mode==='full'&&fullLossLimit?Number(fullLossLimit):null});
      setNotice(mode==='full'?`Full autonomy enabled within a ₹${r.max_daily_loss} daily loss allowance.`:'Semi-autonomous mode active. Each signal requires human approval.');
      await refresh();
    }catch(e){setError(e.message)}finally{setBusy(false)}
  }

  async function switchToPaper(){
    try{await call('/api/execution-mode','POST',{mode:'PAPER'});setExecMode('PAPER');setNotice('Switched to paper execution mode.');await refresh();}
    catch(e){setError(e.message)}
  }
  async function confirmLiveMode(){
    try{
      const r=await call('/api/execution-mode','POST',{mode:'REAL',confirmation:liveConfirm});
      setExecMode('REAL');setLiveModeModal(false);setLiveConfirm('');
      setNotice(r.message);
      await refresh();
    }catch(e){setError(e.message)}
  }

  async function runResearch(){
    setResBusy(true);setError('');
    try{
      const r=await call('/api/research','POST',{
        asset_class:resAssetClass,
        region:resRegion,
        instruments:resInstruments,
        horizon:resHorizon,
        question:resQuestion||'Identify regime, risks, and candidate setups. Do not invent prices or claim certainty.',
        market_context:'Multi-asset research request from dashboard.'
      });
      setResOutput(r.research);
      setNotice('Research complete.');
    }catch(e){setError(e.message)}finally{setResBusy(false)}
  }

  const tickRows=Object.entries(ticks).map(([symbol,v])=>({symbol,ltp:v.ltp,received:v.received_at}));
  const ready=status.readiness?.ready;
  const openOrders=orders.filter(o=>o.status==='OPEN');
  const closedOrders=orders.filter(o=>o.status!=='OPEN');
  const pendingCandidates=candidates.filter(c=>c.status==='PENDING');

  const filteredCandidates=useMemo(()=>candidates.filter(c=>{
    if(sfSymbol&&!c.symbol?.toLowerCase().includes(sfSymbol.toLowerCase())) return false;
    if(sfStatus&&c.status!==sfStatus) return false;
    if(sfSide&&c.side!==sfSide) return false;
    if(sfConfMin&&(c.confidence||0)<Number(sfConfMin)) return false;
    if(sfDate&&c.created_at&&!c.created_at.startsWith(sfDate)) return false;
    return true;
  }),[candidates,sfSymbol,sfStatus,sfSide,sfConfMin,sfDate]);

  const filteredAudit=useMemo(()=>audit.filter(e=>{
    if(afText&&!(
      e.event_type?.toLowerCase().includes(afText.toLowerCase())||
      e.entity_id?.toLowerCase().includes(afText.toLowerCase())||
      e.actor?.toLowerCase().includes(afText.toLowerCase())
    )) return false;
    if(afType&&e.event_type!==afType) return false;
    if(afDate&&e.occurred_at&&!e.occurred_at.startsWith(afDate)) return false;
    return true;
  }),[audit,afText,afType,afDate]);

  const realGate=settings?.real_mode||{};
  const dailyCap=settings?.risk_limits?.max_daily_loss;
  const opMode=status.operating_mode||'SEMI';
  const auditEventTypes=[...new Set(audit.map(e=>e.event_type))].sort();

  return <div className="shell">
    {liveModeModal&&<div className="modal-overlay">
      <div className="modal">
        <div className="modal-header">
          <AlertTriangle color="#ff828b" size={20}/>
          <b>Switch to Live / Real money mode?</b>
          <button className="modal-close secondary" onClick={()=>{setLiveModeModal(false);setLiveConfirm('')}}><X size={16}/></button>
        </div>
        {!realGate.gates_pass&&<div className="error"><AlertTriangle size={16}/><div><b>Real money is blocked by safety gates:</b><ul>{(realGate.blockers||['Checking…']).map(b=><li key={b}>{b}</li>)}</ul></div></div>}
        <p className="muted">Live order execution is <b>not implemented</b> in this development build (HTTP 501). Even when the gates pass, selecting Real places no real orders, and paper orders are paused until you switch back to Paper.</p>
        <p className="muted small">To confirm, type <b>{realGate.confirmation_phrase}</b> exactly:</p>
        <input className="modal-input" value={liveConfirm} onChange={e=>setLiveConfirm(e.target.value)} placeholder={realGate.confirmation_phrase} disabled={!realGate.gates_pass} autoFocus/>
        <div className="actions modal-actions">
          <button className="danger" onClick={confirmLiveMode} disabled={!realGate.gates_pass||liveConfirm.trim()!==realGate.confirmation_phrase}>Confirm real money</button>
          <button className="secondary" onClick={()=>{setLiveModeModal(false);setLiveConfirm('')}}>Cancel</button>
        </div>
      </div>
    </div>}

    <header>
      <div>
        <div className="eyebrow">PAPER / LIVE MODE SELECTOR · SOURCE-BACKED RESEARCH</div>
        <h1>Trabot</h1>
        <p>NSE equities · AI research · Paper execution</p>
      </div>
      <div className="header-right">
        <div className="exec-switch">
          <span className="exec-label">Mode</span>
          <button className={`exec-btn${execMode==='PAPER'?' active':''}`} onClick={switchToPaper}>Paper money</button>
          <button className={`exec-btn exec-btn-live${execMode==='REAL'?' active':''}`} onClick={()=>setLiveModeModal(true)}>Real money</button>
        </div>
        <button className="secondary" onClick={()=>setTheme(theme==='dark'?'light':'dark')}>{theme==='dark'?'☀ Light mode':'☾ Dark mode'}</button>
        <span className={'pill '+(execMode==='REAL'?'red':'green')}>{execMode==='REAL'?'REAL SELECTED · LIVE EXECUTION NOT AVAILABLE':'LIVE ORDERS DISABLED'}</span>
        <span className={'pill '+(ready?'green':'amber')}>{status.readiness?.status||'CHECKS PENDING'}</span>
      </div>
    </header>

    {execMode==='REAL'&&<div className="error"><AlertTriangle size={16}/>Real-money mode is selected, but live order execution is not implemented in this build. No orders (paper or real) will be placed until you switch back to Paper money.</div>}

    <nav className="tab-bar">
      {TABS.map(t=><button key={t.id} className={`tab-btn${tab===t.id?' active':''}`} onClick={()=>{setTab(t.id);setError('');setNotice('')}}>{t.label}{t.id==='suggestions'&&pendingCandidates.length>0?` (${pendingCandidates.length})`:''}</button>)}
    </nav>

    <section className="stats">
      <Metric title="Starting capital" value={'₹'+(account.starting_capital||50000).toLocaleString('en-IN')}/>
      <Metric title="Daily P&L (incl. open)" value={'₹'+(account.daily_pnl||0).toLocaleString('en-IN')}/>
      <Metric title="Open positions" value={account.open_positions??0}/>
      <Metric title="Daily orders" value={account.orders_today??0}/>
    </section>

    {error&&<div className="error"><AlertTriangle size={16}/>{error}</div>}
    {notice&&<div className="notice">{notice}</div>}

    {/* ── DASHBOARD TAB ── */}
    {tab==='dashboard'&&<>
      <section className="panel control-panel">
        <div className="panel-title"><Bot/> Agent controls &amp; operating mode</div>
        <div className="control-row">
          <div><b>Master agent power</b><p className="muted">Independent of manual or autonomous mode. Turning OFF revokes all permissions and engages the kill switch.</p></div>
          <div className="actions">
            <button onClick={startBot} disabled={busy||status.bot_enabled}><Power size={14}/> Start agent</button>
            <button className="secondary" onClick={stopBot} disabled={busy||!status.bot_enabled}>Stop agent</button>
          </div>
        </div>
        <div className="control-row" style={{marginTop:16}}>
          <div>
            <b>Operating mode</b>
            <p className="muted">Semi-autonomous: each signal requires human approval. Full autonomy: agent executes within daily loss limit (paper permission only).</p>
          </div>
          <div className="exec-switch">
            <button className={`exec-btn${opMode==='SEMI'?' active':''}`} disabled={busy||opMode==='SEMI'} onClick={()=>applyOperatingMode('semi')}>Semi-autonomous</button>
            <button className={`exec-btn${opMode==='FULL'?' active':''}`} disabled={busy||opMode==='FULL'||!status.bot_enabled||!ready} onClick={()=>applyOperatingMode('full')}>Full autonomy</button>
          </div>
        </div>
        <div className="autonomy-form" style={{marginTop:12}}>
          <label>Full-autonomy loss allowance (₹, optional)
            <input type="number" min="1" step="1" max={dailyCap} value={fullLossLimit} onChange={e=>setFullLossLimit(e.target.value)} placeholder={dailyCap?`Defaults to daily loss cap ₹${dailyCap}`:'Defaults to daily loss cap'}/>
          </label>
          <p className="muted small">{opMode==='FULL'?`Full autonomy is ON (allowance ₹${status.autonomous_daily_loss_limit}).`:(!status.bot_enabled||!ready)?'Full autonomy needs the agent ON and READY.':'One click switches modes. The allowance cannot exceed your daily loss cap.'}</p>
        </div>
        <div className="readiness">
          <div className={'ready-dot '+(ready?'on':'')}></div>
          <div><b>System status: {ready?'READY':status.bot_enabled?'CHECKS PENDING':'STOPPED'}</b>
            <p className="muted">READY requires agent ON, fresh market feed, refreshed global intelligence and kill switch released.</p></div>
        </div>
        <div className="checks">
          {Object.entries(status.readiness?.checks||{}).map(([k,v])=><span className={'check '+(v?'ok':'pending')} key={k}>{v?'✓':'○'} {k.replaceAll('_',' ')}</span>)}
        </div>
      </section>

      <section className="grid">
        <div className="panel">
          <div className="panel-title"><RadioTower/> NSE market feed
            <button onClick={connectFeed} disabled={busy}>Connect feed</button>
          </div>
          <p className="muted">Upstox V3 stream. READY requires fresh incoming ticks within 10 seconds.</p>
          <table><thead><tr><th>Instrument key</th><th>Last price</th><th>Received (UTC)</th></tr></thead>
          <tbody>{tickRows.length?tickRows.map(x=><tr key={x.symbol}><td>{x.symbol}</td><td>{x.ltp}</td><td>{x.received}</td></tr>):<tr><td colSpan="3">No ticks received yet</td></tr>}</tbody></table>
        </div>
        <div className="panel">
          <div className="panel-title"><ShieldCheck/> Safety &amp; provider
            <div className="actions">
              <button className="danger" onClick={kill}><Power size={14}/> Kill switch</button>
              <button className="secondary" onClick={releaseKillSwitch} disabled={!status.kill_switch||!status.bot_enabled}>Release</button>
            </div>
          </div>
          <div className="kv"><span>Execution mode</span><b>{(status.execution_mode||'PAPER').replace('_',' ')}</b></div>
          <div className="kv"><span>Live orders</span><b className="red">Unavailable in this build</b></div>
          <div className="kv"><span>Kill switch</span><b className={status.kill_switch?'red':''}>{status.kill_switch?'ACTIVE':'Released'}</b></div>
          <div className="kv"><span>Operating mode</span><b>{status.operating_mode||'SEMI'}</b></div>
          <div className="kv"><span>AI provider</span><b>{status.ai_provider||'Not configured'}</b></div>
          <div className="kv"><span>AI model</span><b>{status.ai_model||'—'}</b></div>
          <div className="kv"><span>Web search</span><b>{status.web_search?'Enabled':'Disabled'}</b></div>
          <div className="kv"><span>Intelligence</span><b>{status.intelligence_status||'Not refreshed'}</b></div>
        </div>
      </section>

      <section className="panel autonomy">
        <div className="panel-title"><LockKeyhole/> Trading authority</div>
        <div className="control-row">
          <div><b>Fully autonomous paper mode</b>
            <p className="muted">Use operating mode "Full autonomy" above, or the legacy autonomy toggle below. Reaching the daily loss limit locks autonomous entries until you reset.</p></div>
          <span className={'pill '+(auto?'green':'amber')}>{auto?'AUTONOMOUS ON':'AUTONOMOUS OFF'}</span>
        </div>
        <div className="autonomy-form">
          <label>Autonomous loss allowance (₹)
            <input type="number" min="1" step="1" value={lossLimit} onChange={e=>setLossLimit(e.target.value)} placeholder="Set your session limit"/>
          </label>
          <div className="actions">
            <button onClick={()=>setAutonomy(true)} disabled={busy||auto||!status.bot_enabled||!ready||!lossLimit||Number(lossLimit)<=0}>Enable autonomous mode</button>
            <button className="secondary" onClick={()=>setAutonomy(false)} disabled={!auto}>Disable</button>
          </div>
        </div>
        <div className="control-row lock-row">
          <div><b>Daily loss lock: {status.daily_loss_lock?'ACTIVE':'Clear'}</b>
            <p className="muted small">Reset establishes a fresh allowance baseline from current P&amp;L. Never erases cumulative P&amp;L and does not re-enable autonomy.</p></div>
          <button className="secondary" onClick={resetDailyLock} disabled={!status.daily_loss_lock}>Reset daily lock</button>
        </div>
      </section>

      <section className="panel research">
        <div className="panel-title"><Globe/> Global geopolitics &amp; market intelligence
          <button onClick={refreshIntelligence} disabled={busy}>Refresh intelligence</button>
        </div>
        <p className="muted">Coverage includes geopolitical flashpoints, commodities, macro, central banks and Indian sector transmission. Refresh before each session.</p>
        {status.ai_provider&&<div className="provider-tag">Provider: {status.ai_provider}{status.ai_model?` · ${status.ai_model}`:''}{status.web_search?' · Web search enabled':''}</div>}
        <textarea value={context} onChange={e=>setContext(e.target.value)} placeholder="Optional: add context, watchlist, or specific concerns…" rows="3"/>
        {research?<pre className="research-output">{research}</pre>:<p className="muted">No global intelligence brief yet. Refresh to establish the news-readiness check.</p>}
        <div className="muted small">Last refresh: {status.readiness?.intelligence_last_update||'Never'} · Freshness window: 60 minutes</div>
      </section>

      <section className="panel">
        <div className="panel-title"><FlaskConical/> Multi-asset research
          <button onClick={runResearch} disabled={resBusy}>{resBusy?'Running…':'Run research'}</button>
        </div>
        <p className="muted">Targeted AI research by asset class, region, instruments and horizon. Results are independent of the global intelligence brief.</p>
        <div className="research-form">
          <div className="research-field">
            <label>Asset class</label>
            <select value={resAssetClass} onChange={e=>setResAssetClass(e.target.value)}>
              <option value="both">Equities, commodities &amp; currencies</option>
              <option value="equities">Equities</option>
              <option value="commodities">Commodities</option>
              <option value="currencies">Currencies / FX</option>
            </select>
          </div>
          <div className="research-field">
            <label>Region or venues</label>
            <input type="text" value={resRegion} onChange={e=>setResRegion(e.target.value)} placeholder="e.g. India NSE, US NYSE, global"/>
          </div>
          <div className="research-field">
            <label>Instruments (comma-separated)</label>
            <input type="text" value={resInstruments} onChange={e=>setResInstruments(e.target.value)} placeholder="e.g. RELIANCE, TCS, NIFTY50"/>
          </div>
          <div className="research-field">
            <label>Horizon</label>
            <select value={resHorizon} onChange={e=>setResHorizon(e.target.value)}>
              <option value="intraday">Intraday</option>
              <option value="swing">Swing</option>
              <option value="position">Position</option>
            </select>
          </div>
        </div>
        <label className="research-question-label">Research question</label>
        <textarea value={resQuestion} onChange={e=>setResQuestion(e.target.value)} placeholder="What do you want to know? e.g. What are the key risks for Indian IT stocks this week?" rows="3"/>
        {resOutput&&<pre className="research-output">{resOutput}</pre>}
      </section>

      <section className="panel">
        <div className="panel-title"><Settings/> Runtime configuration
          <div className="actions">
            <button onClick={saveConfig} disabled={busy}>Save</button>
            <button className="secondary" onClick={resetConfigEdit}>Reset</button>
          </div>
        </div>
        <p className="muted">Override .env defaults at runtime without restart. Changes are in-memory only and reset on backend restart.</p>
        <div className="config-grid">
          <div className="config-field">
            <label>Starting capital (₹)</label>
            <input type="number" min="1" step="1000" value={cfgEdit.starting_capital||''} onChange={e=>setCfgEdit(p=>({...p,starting_capital:e.target.value}))}/>
          </div>
          <div className="config-field">
            <label>Max risk per trade (₹)</label>
            <input type="number" min="1" step="1" max={cfg.ceilings?.max_risk_per_trade} value={cfgEdit.max_risk_per_trade||''} onChange={e=>setCfgEdit(p=>({...p,max_risk_per_trade:e.target.value}))}/>
          </div>
          <div className="config-field">
            <label>Max trades per day</label>
            <input type="number" min="1" step="1" max={cfg.ceilings?.max_trades_per_day} value={cfgEdit.max_trades_per_day||''} onChange={e=>setCfgEdit(p=>({...p,max_trades_per_day:e.target.value}))}/>
          </div>
          <div className="config-field">
            <label>Daily loss cap (₹)</label>
            <input type="number" min="1" step="1" max={cfg.ceilings?.max_daily_loss} value={cfgEdit.max_daily_loss||''} onChange={e=>setCfgEdit(p=>({...p,max_daily_loss:e.target.value}))}/>
          </div>
          <div className="config-field">
            <label>Max open positions</label>
            <input type="number" min="1" step="1" max="10" value={cfgEdit.max_open_positions||''} onChange={e=>setCfgEdit(p=>({...p,max_open_positions:e.target.value}))}/>
          </div>
        </div>
        <p className="config-hint">Risk per trade, trades per day, daily loss cap and max open positions are enforced on every new order (the stricter of these and the daily strategy approval applies). The server rejects values above its ceilings (₹{cfg.ceilings?.max_risk_per_trade??'—'} per trade, {cfg.ceilings?.max_trades_per_day??'—'} trades/day, ₹{cfg.ceilings?.max_daily_loss??'—'} daily loss; set in .env). In full autonomy limits can only be tightened. Every change is recorded in the audit ledger.</p>
      </section>
    </>}

    {/* ── TRADES TAB ── */}
    {tab==='trades'&&<>
      <section className="panel">
        <div className="panel-title"><Activity/> Open trades ({openOrders.length})
          <button onClick={refresh}><RefreshCw size={14}/> Refresh</button>
        </div>
        <table><thead><tr><th>Signal</th><th>Symbol</th><th>Side</th><th>Sugg. entry</th><th>Act. entry</th><th>Stop-loss</th><th>Target</th><th>Qty</th><th>Risk ₹</th><th>Status</th></tr></thead>
        <tbody>{openOrders.length?openOrders.map((o,i)=><tr key={o.signal_id||i}>
          <td>{o.signal_id}</td><td>{o.symbol}</td><td>{o.side}</td>
          <td>{o.suggested_entry}</td><td>{o.actual_entry}</td>
          <td>{o.actual_stop_loss}</td><td>{o.actual_target}</td>
          <td>{o.quantity}</td><td>{o.risk}</td><td>{o.status}</td>
        </tr>):<tr><td colSpan="10">No open trades.</td></tr>}</tbody></table>
      </section>
      <section className="panel">
        <div className="panel-title"><Activity/> Closed trades ({closedOrders.length})</div>
        <table><thead><tr><th>Signal</th><th>Symbol</th><th>Side</th><th>Act. entry</th><th>Act. exit</th><th>Gross P&amp;L</th><th>Charges</th><th>Net P&amp;L</th><th>Reason</th></tr></thead>
        <tbody>{closedOrders.length?closedOrders.map((o,i)=><tr key={o.signal_id||i}>
          <td>{o.signal_id}</td><td>{o.symbol}</td><td>{o.side}</td>
          <td>{o.actual_entry}</td><td>{o.actual_exit??'—'}</td>
          <td className={o.gross_pnl>=0?'':'red'}>{o.gross_pnl!=null?`₹${o.gross_pnl}`:'—'}</td>
          <td>{o.charges??'—'}</td>
          <td className={o.net_pnl>=0?'':'red'}>{o.net_pnl!=null?`₹${o.net_pnl}`:'—'}</td>
          <td>{o.exit_reason||'—'}</td>
        </tr>):<tr><td colSpan="9">No closed trades yet.</td></tr>}</tbody></table>
      </section>
    </>}

    {/* ── SUGGESTED TRADES TAB ── */}
    {tab==='suggestions'&&<>
      <section className="panel">
        <div className="panel-title"><BrainCircuit/> Trade candidates &amp; confidence
          <button className="secondary" onClick={()=>window.location.assign(`${API}/api/candidates/export`)}>Export CSV</button>
        </div>
        <div className="filter-row">
          <Filter size={14} className="filter-icon"/>
          <input type="text" placeholder="Symbol" value={sfSymbol} onChange={e=>setSfSymbol(e.target.value)}/>
          <select value={sfStatus} onChange={e=>setSfStatus(e.target.value)}>
            <option value="">All statuses</option>
            <option value="PENDING">Pending</option>
            <option value="APPROVED">Approved</option>
            <option value="REJECTED">Rejected</option>
            <option value="WATCHLIST">Watchlist</option>
          </select>
          <select value={sfSide} onChange={e=>setSfSide(e.target.value)}>
            <option value="">All sides</option>
            <option value="BUY">BUY</option>
            <option value="SELL">SELL</option>
          </select>
          <input type="number" placeholder="Min confidence" value={sfConfMin} onChange={e=>setSfConfMin(e.target.value)} style={{width:120}}/>
          <input type="date" value={sfDate} onChange={e=>setSfDate(e.target.value)} title="Filter by date (UTC created_at)"/>
          <button className="secondary" onClick={()=>{setSfSymbol('');setSfStatus('');setSfSide('');setSfConfMin('');setSfDate('')}}>Clear</button>
        </div>
        <p className="muted small">Showing {filteredCandidates.length} of {candidates.length} candidates. Every candidate is retained in the audit ledger with its rationale and review evidence.</p>
        <table><thead><tr><th>Symbol</th><th>Side</th><th>Entry</th><th>Stop-loss</th><th>Target</th><th>Confidence</th><th>Strategy</th><th>Status</th><th>Decision</th></tr></thead>
        <tbody>{filteredCandidates.length?filteredCandidates.map(c=><tr key={c.candidate_id}>
          <td>{c.symbol}<div className="muted small">{c.candidate_id}</div></td>
          <td>{c.side}</td><td>{c.entry}</td><td>{c.stop_loss}</td><td>{c.target}</td>
          <td>{c.confidence}/100</td><td>{c.strategy_version}</td><td>{c.status}</td>
          <td>{c.status==='PENDING'?<div className="actions">
            <button onClick={()=>decideCandidate(c.candidate_id,'APPROVED')}>Approve</button>
            <button className="secondary" onClick={()=>decideCandidate(c.candidate_id,'WATCHLIST')}>Watch</button>
            <button className="secondary" onClick={()=>decideCandidate(c.candidate_id,'REJECTED')}>Reject</button>
          </div>:'—'}</td>
        </tr>):<tr><td colSpan="9">No candidates match current filters.</td></tr>}</tbody></table>
      </section>
    </>}

    {/* ── AUDIT TAB ── */}
    {tab==='audit'&&<>
      <section className="panel">
        <div className="panel-title"><Activity/> Immutable audit ledger
          <div className="actions">
            <button onClick={refresh}><RefreshCw size={14}/> Refresh</button>
            <button className="secondary" onClick={async()=>{try{const v=await call('/api/audit/verify');setNotice(v.valid?`Audit chain verified: ${v.verified_events} events.`:`Audit chain integrity failure at sequence ${v.failed_seq}.`);}catch(e){setError(e.message)}}}>Verify chain</button>
          </div>
        </div>
        <div className="filter-row">
          <Filter size={14} className="filter-icon"/>
          <input type="text" placeholder="Text, entity or actor…" value={afText} onChange={e=>setAfText(e.target.value)}/>
          <select value={afType} onChange={e=>setAfType(e.target.value)}>
            <option value="">All event types</option>
            {auditEventTypes.map(t=><option key={t} value={t}>{t}</option>)}
          </select>
          <input type="date" value={afDate} onChange={e=>setAfDate(e.target.value)} title="Filter by date (UTC occurred_at)"/>
          <button className="secondary" onClick={()=>{setAfText('');setAfType('');setAfDate('')}}>Clear</button>
        </div>
        <p className="muted small">Append-only SQLite event log with SHA-256 hash chaining. Showing {filteredAudit.length} of {audit.length} events.</p>
        <table><thead><tr><th>Seq</th><th>Time (UTC)</th><th>Event</th><th>Actor</th><th>Entity</th><th>Hash</th></tr></thead>
        <tbody>{filteredAudit.length?filteredAudit.map(e=><tr key={e.event_id}>
          <td>{e.seq}</td><td>{e.occurred_at}</td><td>{e.event_type}</td>
          <td>{e.actor||'—'}</td><td>{e.entity_id||'—'}</td>
          <td>{e.event_hash?.slice(0,14)}…</td>
        </tr>):<tr><td colSpan="6">No events match current filters.</td></tr>}</tbody></table>
      </section>
    </>}

    <footer>Development release v2.0 · Paper mode · Live execution disabled · Not production-cleared.</footer>
  </div>
}

function Metric({title,value}){return <div className="metric"><span>{title}</span><strong>{value}</strong></div>}
