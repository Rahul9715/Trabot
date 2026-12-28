import React,{useEffect,useState,useMemo} from 'react';
import {OptionsTab,Sources} from './Options.jsx';
import {BacktestTab} from './Backtest.jsx';
import {StocksTab} from './Stocks.jsx';
import {Activity,ShieldCheck,RadioTower,BrainCircuit,Power,RefreshCw,AlertTriangle,
        Bot,Globe,LockKeyhole,Settings,FlaskConical,X,Filter,Zap,CheckSquare} from 'lucide-react';

const API='http://127.0.0.1:8000';
const TABS=[
  {id:'dashboard',label:'Dashboard'},
  {id:'stocks',label:'Stocks'},
  {id:'trades',label:'Trades'},
  {id:'suggestions',label:'Suggested Trades'},
  {id:'options',label:'Options'},
  {id:'backtest',label:'Backtest'},
  {id:'audit',label:'Audit Ledger'},
];
const STRATEGIES=[
  {value:'ORB',label:'Opening Range Breakout'},
  {value:'VWAP',label:'VWAP Mean Reversion'},
  {value:'RSI',label:'RSI Crossover'},
  {value:'MOMENTUM',label:'EMA Crossover (Momentum)'},
  {value:'ALL',label:'All strategies simultaneously'},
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

  // Execution mode
  const [execMode,setExecMode]=useState('PAPER');
  const [liveModeModal,setLiveModeModal]=useState(false);
  const [liveConfirm,setLiveConfirm]=useState('');

  // Operating mode
  const [operMode,setOperMode]=useState('semi');
  const [fullLossLimit,setFullLossLimit]=useState('');

  // Session approval
  const [approval,setApproval]=useState(null);
  const [approvalEdit,setApprovalEdit]=useState({symbols:'',max_risk_per_trade:500,max_daily_loss:2000,max_trades:5,hours_valid:8});

  // Strategy config
  const [strat,setStrat]=useState({});
  const [stratEdit,setStratEdit]=useState({});
  const [stratBusy,setStratBusy]=useState(false);

  // Multi-asset research
  const [resAssetClass,setResAssetClass]=useState('both');
  const [resRegion,setResRegion]=useState('');
  const [resInstruments,setResInstruments]=useState('');
  const [resHorizon,setResHorizon]=useState('intraday');
  const [resQuestion,setResQuestion]=useState('');
  const [resOutput,setResOutput]=useState('');
  const [resSources,setResSources]=useState([]);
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
    const r=await fetch(API+path,{method,headers:{'Content-Type':'application/json'},...(body!==undefined?{body:JSON.stringify(body)}:{})});
    const j=await r.json();if(!r.ok) throw Error(j.detail||'Request failed');return j;
  }
  async function refresh(){
    try{
      const [s,a,o,m,i,ev,cs,ap]=await Promise.all([
        call('/api/status'),call('/api/account'),call('/api/orders'),call('/api/market/latest'),
        call('/api/intelligence/latest'),call('/api/audit/events?limit=100'),call('/api/candidates'),
        call('/api/approval'),
      ]);
      setStatus(s);setAccount(a);setOrders(o);setTicks(m.ticks||{});
      setResearch(i.brief||'');setAudit(ev||[]);setCandidates(cs||[]);
      setAuto(!!s.autonomous_mode);
      setExecMode(s.execution_mode||'PAPER');
      setOperMode(s.operating_mode==='FULL'?'full':'semi');
      setApproval(ap.active?ap.approval:null);
      setError('');
    }catch(e){setError('Backend not reachable. Start FastAPI on port 8000.')}
  }
  async function loadConfig(){
    try{
      const [c,sc]=await Promise.all([call('/api/config'),call('/api/strategy/config')]);
      setCfg(c);setCfgEdit(c);
      setStrat(sc);setStratEdit(sc);
    }catch(e){}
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
    try{await call('/api/bot','POST',{enabled:false});setAuto(false);setNotice('Agent stopped.');await refresh();}
    catch(e){setError(e.message)}finally{setBusy(false)}
  }
  async function kill(){
    try{await call('/api/kill-switch','POST',{});setAuto(false);setNotice('Kill switch engaged.');await refresh();}
    catch(e){setError(e.message)}
  }
  async function releaseKillSwitch(){
    try{const r=await call('/api/kill-switch/reset','POST',{});setNotice(r.message);await refresh();}
    catch(e){setError(e.message)}
  }
  async function refreshIntelligence(){
    setBusy(true);setError('');setNotice('Refreshing global market intelligence…');
    try{const r=await call('/api/intelligence/refresh','POST',{extra_context:context});setResearch(r.brief);setNotice('Intelligence updated.');await refresh();}
    catch(e){setError(e.message)}finally{setBusy(false)}
  }
  async function connectFeed(){
    setBusy(true);setError('');
    try{await call('/api/market/connect','POST',{instrument_keys:['NSE_INDEX|Nifty 50','NSE_INDEX|Nifty Bank']});setNotice('Market feed connection requested.');}
    catch(e){setError(e.message)}finally{setBusy(false)}
  }
  async function decideCandidate(id,decision){
    try{await call(`/api/candidates/${id}/decision`,'POST',{decision,reason:decision==='REJECTED'?'Rejected from dashboard':'Approved from dashboard'});setNotice(`Candidate ${decision}`);await refresh();}
    catch(e){setError(e.message)}
  }
  async function resetDailyLock(){
    setError('');setNotice('');
    try{const r=await call('/api/daily-lock/reset','POST',{});setNotice(r.reset?'Daily loss lock reset. Cumulative P&L retained.':r.message);await refresh();}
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
      if(cfgEdit.max_open_positions!=null) payload.max_open_positions=parseInt(cfgEdit.max_open_positions);
      const updated=await call('/api/config','PATCH',payload);
      setCfg(updated);setCfgEdit(updated);setNotice('Configuration saved.');await refresh();
    }catch(e){setError(e.message)}finally{setBusy(false)}
  }
  async function saveStrategyConfig(){
    setStratBusy(true);setError('');setNotice('');
    try{
      const updated=await call('/api/strategy/config','PATCH',{
        strategy_enabled:stratEdit.strategy_enabled,
        strategy_name:stratEdit.strategy_name,
        orb_minutes:Number(stratEdit.orb_minutes),
        orb_breakout_pct:Number(stratEdit.orb_breakout_pct),
        orb_stop_pct:Number(stratEdit.orb_stop_pct),
        vwap_deviation_pct:Number(stratEdit.vwap_deviation_pct),
        rsi_period:parseInt(stratEdit.rsi_period),
        rsi_oversold:Number(stratEdit.rsi_oversold),
        rsi_overbought:Number(stratEdit.rsi_overbought),
        rsi_stop_pct:Number(stratEdit.rsi_stop_pct),
        ema_fast:parseInt(stratEdit.ema_fast),
        ema_slow:parseInt(stratEdit.ema_slow),
        momentum_stop_pct:Number(stratEdit.momentum_stop_pct),
        risk_reward_ratio:Number(stratEdit.risk_reward_ratio),
        position_size_pct:Number(stratEdit.position_size_pct),
        max_tick_history:parseInt(stratEdit.max_tick_history),
        entry_tolerance_pct:Number(stratEdit.entry_tolerance_pct),
        stale_tick_seconds:parseInt(stratEdit.stale_tick_seconds),
      });
      setStrat(updated);setStratEdit(updated);setNotice('Strategy configuration saved. Engine will apply immediately.');
    }catch(e){setError(e.message)}finally{setStratBusy(false)}
  }

  async function applyOperatingMode(){
    setError('');setNotice('');
    try{
      await call('/api/bot/mode','POST',{mode:operMode,max_daily_loss:operMode==='full'?Number(fullLossLimit):null});
      setNotice(operMode==='full'?'Full autonomy enabled.':'Semi-autonomous mode active.');
      await refresh();
    }catch(e){setError(e.message)}
  }
  async function switchToPaper(){
    try{await call('/api/execution-mode','POST',{mode:'PAPER'});setExecMode('PAPER');setNotice('Switched to paper mode.');await refresh();}
    catch(e){setError(e.message)}
  }
  async function confirmLiveMode(){
    if(liveConfirm!=='I AGREEE'){setError("Type exactly: I AGREEE (three E's)");return;}
    try{
      await call('/api/execution-mode','POST',{mode:'LIVE_SELECTED'});
      setExecMode('LIVE_SELECTED');setLiveModeModal(false);setLiveConfirm('');
      setNotice('Live mode selected. Live orders remain HTTP 501 — no real execution.');
      await refresh();
    }catch(e){setError(e.message)}
  }
  async function createApproval(){
    setError('');setNotice('');
    try{
      const symbols=approvalEdit.symbols.split(',').map(s=>s.trim()).filter(Boolean);
      if(!symbols.length){setError('Enter at least one symbol');return;}
      const r=await call('/api/approval/session','POST',{
        symbols,
        max_risk_per_trade:Number(approvalEdit.max_risk_per_trade),
        max_daily_loss:Number(approvalEdit.max_daily_loss),
        max_trades:parseInt(approvalEdit.max_trades),
        hours_valid:parseInt(approvalEdit.hours_valid),
      });
      setApproval(r.approval);setNotice(`Session approval created for: ${r.approval.symbols.join(', ')} | Expires: ${r.approval.expires_at}`);
      await refresh();
    }catch(e){setError(e.message)}
  }
  async function revokeApproval(){
    try{await call('/api/approval/session','DELETE');setApproval(null);setNotice('Session approval revoked.');await refresh();}
    catch(e){setError(e.message)}
  }
  async function runResearch(){
    setResBusy(true);setError('');
    try{
      const r=await call('/api/research','POST',{
        asset_class:resAssetClass,region:resRegion,instruments:resInstruments,
        horizon:resHorizon,
        question:resQuestion||'Identify regime, risks, and candidate setups. Do not invent prices.',
        market_context:'Multi-asset research request from dashboard.'
      });
      setResOutput(r.research);setResSources(r.sources||[]);setNotice(r.mode==='SOURCES_ONLY'?'Evidence retrieved from SearXNG (no LLM key set — showing raw sources).':'Research complete.');
    }catch(e){setError(e.message)}finally{setResBusy(false)}
  }

  const tickRows=Object.entries(ticks).map(([k,v])=>({key:k,ltp:v.ltp,received:v.received_at}));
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
    if(afText&&!(e.event_type?.toLowerCase().includes(afText.toLowerCase())||
      e.entity_id?.toLowerCase().includes(afText.toLowerCase())||
      e.actor?.toLowerCase().includes(afText.toLowerCase()))) return false;
    if(afType&&e.event_type!==afType) return false;
    if(afDate&&e.occurred_at&&!e.occurred_at.startsWith(afDate)) return false;
    return true;
  }),[audit,afText,afType,afDate]);
  const auditEventTypes=[...new Set(audit.map(e=>e.event_type))].sort();

  function SF(label,value,onChange,type='text',extra={}){
    return <div className="config-field">
      <label>{label}</label>
      {type==='select'?<select value={value} onChange={e=>onChange(e.target.value)} className="mode-select" style={{width:'100%'}}>{extra.options.map(o=><option key={o.v} value={o.v}>{o.l}</option>)}</select>
       :type==='check'?<label className="toggle-row"><input type="checkbox" checked={!!value} onChange={e=>onChange(e.target.checked)}/><span>{value?'Enabled':'Disabled'}</span></label>
       :<input type={type} value={value||''} onChange={e=>onChange(e.target.value)} {...extra}/>}
    </div>;
  }

  return <div className="shell">
    {liveModeModal&&<div className="modal-overlay">
      <div className="modal">
        <div className="modal-header"><AlertTriangle color="#ff828b" size={20}/>
          <b>Switch to Live / Real money mode?</b>
          <button className="modal-close secondary" onClick={()=>{setLiveModeModal(false);setLiveConfirm('')}}><X size={16}/></button>
        </div>
        <p className="muted">Live order execution remains <b>HTTP 501</b> in this development build. This is a UI preference only.</p>
        <p className="muted small">Type <b>I AGREEE</b> exactly (three E's) to confirm:</p>
        <input className="modal-input" value={liveConfirm} onChange={e=>setLiveConfirm(e.target.value)} placeholder="I AGREEE" autoFocus/>
        <div className="actions modal-actions">
          <button className="danger" onClick={confirmLiveMode} disabled={liveConfirm!=='I AGREEE'}>Confirm</button>
          <button className="secondary" onClick={()=>{setLiveModeModal(false);setLiveConfirm('')}}>Cancel</button>
        </div>
      </div>
    </div>}

    <header>
      <div>
        <div className="eyebrow">PAPER / LIVE MODE SELECTOR · SOURCE-BACKED RESEARCH · MULTI-STRATEGY ENGINE</div>
        <h1><span className="brand-mark">T</span>Trabot</h1>
        <p>NSE equities &amp; options · trend-filtered strategies · SearXNG-backed research · backtested · paper execution</p>
      </div>
      <div className="header-right">
        <div className="exec-switch">
          <span className="exec-label">Mode</span>
          <button className={`exec-btn${execMode==='PAPER'?' active':''}`} onClick={switchToPaper}>Paper money</button>
          <button className={`exec-btn exec-btn-live${execMode==='LIVE_SELECTED'?' active':''}`} onClick={()=>setLiveModeModal(true)}>Real money</button>
        </div>
        {status.strategy_enabled&&<span className="pill green" style={{fontSize:10}}>⚡ {status.strategy_name} ACTIVE</span>}
        <button className="secondary" onClick={()=>setTheme(theme==='dark'?'light':'dark')}>{theme==='dark'?'☀ Light':'☾ Dark'}</button>
        <span className="pill green">LIVE ORDERS DISABLED</span>
        <span className={'pill '+(ready?'green':'amber')}>{status.readiness?.status||'CHECKS PENDING'}</span>
      </div>
    </header>

    <nav className="tab-bar">
      {TABS.map(t=><button key={t.id} className={`tab-btn${tab===t.id?' active':''}`}
        onClick={()=>{setTab(t.id);setError('');setNotice('')}}>
        {t.label}{t.id==='suggestions'&&pendingCandidates.length>0?` (${pendingCandidates.length})`:''}
      </button>)}
    </nav>

    {tab!=='stocks'&&<section className="stats">
      <Metric title="Starting capital" value={'₹'+(account.starting_capital||100000).toLocaleString('en-IN')}/>
      <Metric title="Daily P&L (incl. open)" value={'₹'+(account.daily_pnl||0).toLocaleString('en-IN')} red={(account.daily_pnl||0)<0}/>
      <Metric title="Open positions" value={account.open_positions??0}/>
      <Metric title="Candidates pending" value={pendingCandidates.length}/>
    </section>}

    {error&&<div className="error"><AlertTriangle size={16}/>{error}</div>}
    {notice&&<div className="notice">{notice}</div>}

    {/* ── DASHBOARD TAB ── */}
    {tab==='dashboard'&&<>
      {/* Agent controls */}
      <section className="panel control-panel">
        <div className="panel-title"><Bot/> Agent controls &amp; operating mode</div>
        <div className="control-row">
          <div><b>Master agent power</b><p className="muted">Turning OFF revokes all permissions and engages the kill switch.</p></div>
          <div className="actions">
            <button onClick={startBot} disabled={busy||status.bot_enabled}><Power size={14}/> Start agent</button>
            <button className="secondary" onClick={stopBot} disabled={busy||!status.bot_enabled}>Stop agent</button>
          </div>
        </div>
        <div className="control-row" style={{marginTop:16}}>
          <div><b>Operating mode</b>
            <p className="muted">Semi: human approves each signal. Full: auto-executes within daily loss limit (paper only).</p></div>
          <select className="mode-select" value={operMode} onChange={e=>setOperMode(e.target.value)}>
            <option value="semi">Semi-autonomous · human approves</option>
            <option value="full">Full autonomy · paper permission</option>
          </select>
        </div>
        {operMode==='full'&&<div className="autonomy-form" style={{marginTop:12}}>
          <label>Daily loss limit for full autonomy (₹)<input type="number" min="1" value={fullLossLimit} onChange={e=>setFullLossLimit(e.target.value)} placeholder="e.g. 2000"/></label>
          <div className="actions">
            <button onClick={applyOperatingMode} disabled={busy||!status.bot_enabled||!ready||!fullLossLimit||Number(fullLossLimit)<=0}>Apply full-autonomy limit</button>
          </div>
        </div>}
        {operMode==='semi'&&<div className="actions" style={{marginTop:12}}>
          <button className="secondary" onClick={applyOperatingMode} disabled={busy||!status.bot_enabled}>Apply semi-autonomous mode</button>
        </div>}
        <div className="readiness">
          <div className={'ready-dot '+(ready?'on':'')}></div>
          <div><b>System status: {ready?'READY':status.bot_enabled?'CHECKS PENDING':'STOPPED'}</b>
            <p className="muted">READY requires agent ON, fresh market feed, refreshed global intelligence and kill switch released.</p></div>
        </div>
        <div className="checks">
          {Object.entries(status.readiness?.checks||{}).map(([k,v])=><span className={'check '+(v?'ok':'pending')} key={k}>{v?'✓':'○'} {k.replaceAll('_',' ')}</span>)}
        </div>
      </section>

      {/* Market feed + Safety */}
      <section className="grid">
        <div className="panel">
          <div className="panel-title"><RadioTower/> NSE market feed
            <button onClick={connectFeed} disabled={busy}>Connect feed</button>
          </div>
          <p className="muted">Upstox V3 stream. READY requires fresh ticks within {strat.stale_tick_seconds||5}s.</p>
          <table><thead><tr><th>Instrument</th><th>LTP</th><th>Received (UTC)</th></tr></thead>
          <tbody>{tickRows.length?tickRows.map(x=><tr key={x.key}><td>{x.key}</td><td>₹{x.ltp}</td><td>{x.received}</td></tr>):<tr><td colSpan="3">No ticks received yet</td></tr>}</tbody></table>
        </div>
        <div className="panel">
          <div className="panel-title"><ShieldCheck/> Safety &amp; provider
            <div className="actions">
              <button className="danger" onClick={kill}><Power size={14}/> Kill switch</button>
              <button className="secondary" onClick={releaseKillSwitch} disabled={!status.kill_switch||!status.bot_enabled}>Release</button>
            </div>
          </div>
          <div className="kv"><span>Execution mode</span><b>{(status.execution_mode||'PAPER').replace('_',' ')}</b></div>
          <div className="kv"><span>Live orders</span><b className="red">Unavailable — HTTP 501</b></div>
          <div className="kv"><span>Kill switch</span><b className={status.kill_switch?'red':''}>{status.kill_switch?'ACTIVE':'Released'}</b></div>
          <div className="kv"><span>Operating mode</span><b>{status.operating_mode||'SEMI'}</b></div>
          <div className="kv"><span>Strategy engine</span><b className={status.strategy_enabled?'':'amber'}>{status.strategy_enabled?`${status.strategy_name} running`:'Disabled'}</b></div>
          <div className="kv"><span>Session approval</span><b className={status.approval_active?'':'amber'}>{status.approval_active?`Active · expires ${status.approval_expires?.slice(0,19).replace('T',' ')}Z`:'None — orders blocked'}</b></div>
          <div className="kv"><span>AI provider</span><b>{status.ai_provider||'Not configured'}</b></div>
          <div className="kv"><span>AI model</span><b>{status.ai_model||'—'}</b></div>
          <div className="kv"><span>Web search</span><b>{status.web_search?'Enabled':'Disabled'}</b></div>
        </div>
      </section>

      {/* Session Approval */}
      <section className="panel">
        <div className="panel-title"><CheckSquare/> Session approval
          {approval&&<div className="actions"><button className="secondary" onClick={revokeApproval}>Revoke</button></div>}
        </div>
        {approval?<>
          <div className="approval-active">
            <span className="pill green">APPROVAL ACTIVE</span>
            <span className="muted" style={{fontSize:12,marginLeft:12}}>Expires: {approval.expires_at?.slice(0,19).replace('T',' ')}Z</span>
          </div>
          <div className="config-grid" style={{marginTop:12}}>
            <div className="config-field"><label>Approved symbols</label><div className="approval-val">{approval.symbols?.join(', ')}</div></div>
            <div className="config-field"><label>Max risk/trade (₹)</label><div className="approval-val">₹{approval.max_risk_per_trade}</div></div>
            <div className="config-field"><label>Max daily loss (₹)</label><div className="approval-val">₹{approval.max_daily_loss}</div></div>
            <div className="config-field"><label>Max trades today</label><div className="approval-val">{approval.max_trades}</div></div>
          </div>
        </>:<>
          <p className="muted">Without a session approval, paper orders are blocked. Create one to allow the strategy engine to submit candidates as paper orders (in full-autonomy mode) or for manual order placement.</p>
          <div className="config-grid">
            {SF('Approved symbols (comma-separated)',approvalEdit.symbols,v=>setApprovalEdit(p=>({...p,symbols:v})),'text',{placeholder:'RELIANCE,TCS,NIFTY50'})}
            {SF('Max risk per trade (₹)',approvalEdit.max_risk_per_trade,v=>setApprovalEdit(p=>({...p,max_risk_per_trade:v})),'number',{min:1,max:10000,step:50})}
            {SF('Max daily loss (₹)',approvalEdit.max_daily_loss,v=>setApprovalEdit(p=>({...p,max_daily_loss:v})),'number',{min:1,step:100})}
            {SF('Max trades today',approvalEdit.max_trades,v=>setApprovalEdit(p=>({...p,max_trades:v})),'number',{min:1,max:50,step:1})}
            {SF('Valid for (hours)',approvalEdit.hours_valid,v=>setApprovalEdit(p=>({...p,hours_valid:v})),'number',{min:1,max:24,step:1})}
          </div>
          <div className="actions" style={{marginTop:12}}>
            <button onClick={createApproval}>Create session approval</button>
          </div>
        </>}
      </section>

      {/* Strategy Engine */}
      <section className="panel">
        <div className="panel-title"><Zap/> Strategy engine — auto signal generation
          <div className="actions">
            <button onClick={saveStrategyConfig} disabled={stratBusy}>Save strategy config</button>
            <button className="secondary" onClick={()=>setStratEdit({...strat})}>Reset</button>
          </div>
        </div>
        <p className="muted">Runs ORB, VWAP, RSI and EMA crossover strategies every second on live tick data. Generates candidates automatically in the Suggested Trades tab.</p>
        <div className="config-grid" style={{gridTemplateColumns:'repeat(3,1fr)'}}>
          <div className="config-field" style={{gridColumn:'1/-1'}}>
            <label>Strategy engine</label>
            <label className="toggle-row">
              <input type="checkbox" checked={!!stratEdit.strategy_enabled} onChange={e=>setStratEdit(p=>({...p,strategy_enabled:e.target.checked}))}/>
              <span style={{marginLeft:8}}>{stratEdit.strategy_enabled?'Enabled — running on live ticks':'Disabled'}</span>
            </label>
          </div>
          <div className="config-field" style={{gridColumn:'1/-1'}}>
            <label>Active strategy</label>
            <select className="mode-select" style={{width:'100%'}} value={stratEdit.strategy_name||'ORB'} onChange={e=>setStratEdit(p=>({...p,strategy_name:e.target.value}))}>
              {STRATEGIES.map(s=><option key={s.value} value={s.value}>{s.label}</option>)}
            </select>
          </div>
        </div>
        <div className="strat-sections">
          <div className="strat-section">
            <div className="strat-label">📈 Opening Range Breakout (ORB)</div>
            <div className="config-grid">
              {SF('Range minutes (default 15)',stratEdit.orb_minutes,v=>setStratEdit(p=>({...p,orb_minutes:v})),'number',{min:1,max:60,step:1})}
              {SF('Breakout threshold %',stratEdit.orb_breakout_pct,v=>setStratEdit(p=>({...p,orb_breakout_pct:v})),'number',{min:0.01,max:5,step:0.05})}
              {SF('Stop loss % from entry',stratEdit.orb_stop_pct,v=>setStratEdit(p=>({...p,orb_stop_pct:v})),'number',{min:0.1,max:10,step:0.1})}
            </div>
          </div>
          <div className="strat-section">
            <div className="strat-label">📊 VWAP Mean Reversion</div>
            <div className="config-grid">
              {SF('Deviation % to trigger',stratEdit.vwap_deviation_pct,v=>setStratEdit(p=>({...p,vwap_deviation_pct:v})),'number',{min:0.1,max:10,step:0.1})}
            </div>
          </div>
          <div className="strat-section">
            <div className="strat-label">📉 RSI Crossover</div>
            <div className="config-grid">
              {SF('RSI period',stratEdit.rsi_period,v=>setStratEdit(p=>({...p,rsi_period:v})),'number',{min:2,max:50,step:1})}
              {SF('Oversold level',stratEdit.rsi_oversold,v=>setStratEdit(p=>({...p,rsi_oversold:v})),'number',{min:10,max:50,step:1})}
              {SF('Overbought level',stratEdit.rsi_overbought,v=>setStratEdit(p=>({...p,rsi_overbought:v})),'number',{min:50,max:90,step:1})}
              {SF('Stop loss % from entry',stratEdit.rsi_stop_pct,v=>setStratEdit(p=>({...p,rsi_stop_pct:v})),'number',{min:0.1,max:10,step:0.1})}
            </div>
          </div>
          <div className="strat-section">
            <div className="strat-label">⚡ EMA Crossover (Momentum)</div>
            <div className="config-grid">
              {SF('Fast EMA period',stratEdit.ema_fast,v=>setStratEdit(p=>({...p,ema_fast:v})),'number',{min:2,max:50,step:1})}
              {SF('Slow EMA period',stratEdit.ema_slow,v=>setStratEdit(p=>({...p,ema_slow:v})),'number',{min:5,max:200,step:1})}
              {SF('Stop loss % from entry',stratEdit.momentum_stop_pct,v=>setStratEdit(p=>({...p,momentum_stop_pct:v})),'number',{min:0.1,max:10,step:0.1})}
            </div>
          </div>
          <div className="strat-section">
            <div className="strat-label">⚙ General strategy parameters</div>
            <div className="config-grid">
              {SF('Risk:Reward ratio',stratEdit.risk_reward_ratio,v=>setStratEdit(p=>({...p,risk_reward_ratio:v})),'number',{min:1,max:10,step:0.1})}
              {SF('Position size % of capital',stratEdit.position_size_pct,v=>setStratEdit(p=>({...p,position_size_pct:v})),'number',{min:0.1,max:10,step:0.1})}
              {SF('Entry tolerance %',stratEdit.entry_tolerance_pct,v=>setStratEdit(p=>({...p,entry_tolerance_pct:v})),'number',{min:0.01,max:5,step:0.05})}
              {SF('Stale tick max (seconds)',stratEdit.stale_tick_seconds,v=>setStratEdit(p=>({...p,stale_tick_seconds:v})),'number',{min:1,max:60,step:1})}
              {SF('Tick history buffer (per instrument)',stratEdit.max_tick_history,v=>setStratEdit(p=>({...p,max_tick_history:v})),'number',{min:50,max:5000,step:50})}
            </div>
          </div>
        </div>
      </section>

      {/* Trading authority */}
      <section className="panel autonomy">
        <div className="panel-title"><LockKeyhole/> Trading authority</div>
        <div className="control-row">
          <div><b>Fully autonomous paper mode</b>
            <p className="muted">Use operating mode "Full autonomy" above. Reaching the daily loss limit locks autonomous entries until reset.</p></div>
          <span className={'pill '+(auto?'green':'amber')}>{auto?'AUTONOMOUS ON':'AUTONOMOUS OFF'}</span>
        </div>
        <div className="autonomy-form">
          <label>Autonomous loss allowance (₹)<input type="number" min="1" value={lossLimit} onChange={e=>setLossLimit(e.target.value)} placeholder="e.g. 2000"/></label>
          <div className="actions">
            <button onClick={()=>setAutonomy(true)} disabled={busy||auto||!status.bot_enabled||!ready||!lossLimit||Number(lossLimit)<=0}>Enable autonomous mode</button>
            <button className="secondary" onClick={()=>setAutonomy(false)} disabled={!auto}>Disable</button>
          </div>
        </div>
        <div className="control-row lock-row">
          <div><b>Daily loss lock: {status.daily_loss_lock?'ACTIVE':'Clear'}</b>
            <p className="muted small">Reset establishes a fresh allowance baseline. Never erases cumulative P&amp;L and does not re-enable autonomy.</p></div>
          <button className="secondary" onClick={resetDailyLock} disabled={!status.daily_loss_lock}>Reset daily lock</button>
        </div>
      </section>

      {/* Global intelligence */}
      <section className="panel research">
        <div className="panel-title"><Globe/> Global geopolitics &amp; market intelligence
          <button onClick={refreshIntelligence} disabled={busy}>Refresh</button>
        </div>
        {status.ai_provider&&<div className="provider-tag">Provider: {status.ai_provider}{status.ai_model?` · ${status.ai_model}`:''}{status.web_search?' · Web search enabled':''}</div>}
        <textarea value={context} onChange={e=>setContext(e.target.value)} placeholder="Optional context, watchlist, or specific concerns…" rows="3"/>
        {research?<pre className="research-output">{research}</pre>:<p className="muted">No intelligence brief yet. Refresh to pass the READY check.</p>}
        <div className="muted small">Last refresh: {status.readiness?.intelligence_last_update||'Never'} · Window: 60 min</div>
      </section>

      {/* Multi-asset research */}
      <section className="panel">
        <div className="panel-title"><FlaskConical/> Multi-asset research
          <button onClick={runResearch} disabled={resBusy}>{resBusy?'Running…':'Run research'}</button>
        </div>
        <div className="research-form">
          <div className="research-field"><label>Asset class</label>
            <select value={resAssetClass} onChange={e=>setResAssetClass(e.target.value)}>
              <option value="both">Equities, commodities &amp; currencies</option>
              <option value="equities">Equities</option><option value="commodities">Commodities</option><option value="currencies">Currencies / FX</option>
            </select></div>
          <div className="research-field"><label>Region or venues</label><input type="text" value={resRegion} onChange={e=>setResRegion(e.target.value)} placeholder="e.g. India NSE"/></div>
          <div className="research-field"><label>Instruments (comma-separated)</label><input type="text" value={resInstruments} onChange={e=>setResInstruments(e.target.value)} placeholder="e.g. RELIANCE,TCS"/></div>
          <div className="research-field"><label>Horizon</label>
            <select value={resHorizon} onChange={e=>setResHorizon(e.target.value)}>
              <option value="intraday">Intraday</option><option value="swing">Swing</option><option value="position">Position</option>
            </select></div>
        </div>
        <label className="research-question-label">Research question</label>
        <textarea value={resQuestion} onChange={e=>setResQuestion(e.target.value)} placeholder="e.g. What are key risks for Indian IT stocks this week?" rows="3"/>
        {resOutput&&<pre className="research-output">{resOutput}</pre>}
        <Sources sources={resSources}/>
      </section>

      {/* Runtime config */}
      <section className="panel">
        <div className="panel-title"><Settings/> Runtime configuration
          <div className="actions">
            <button onClick={saveConfig} disabled={busy}>Save</button>
            <button className="secondary" onClick={()=>setCfgEdit({...cfg})}>Reset</button>
          </div>
        </div>
        <div className="config-grid">
          {SF('Starting capital (₹)',cfgEdit.starting_capital,v=>setCfgEdit(p=>({...p,starting_capital:v})),'number',{min:1,step:10000})}
          {SF('Max risk per trade (₹)',cfgEdit.max_risk_per_trade,v=>setCfgEdit(p=>({...p,max_risk_per_trade:v})),'number',{min:1,step:50})}
          {SF('Max trades per day',cfgEdit.max_trades_per_day,v=>setCfgEdit(p=>({...p,max_trades_per_day:v})),'number',{min:1,max:50,step:1})}
          {SF('Max open positions',cfgEdit.max_open_positions,v=>setCfgEdit(p=>({...p,max_open_positions:v})),'number',{min:1,max:10,step:1})}
        </div>
        <p className="config-hint">Max open positions enforced immediately. Other fields update display and session approval defaults. Strategy auto-sizes quantity from max_risk_per_trade and position_size_pct.</p>
      </section>
    </>}

    {/* ── TRADES TAB ── */}
    {tab==='stocks'&&<StocksTab call={call}/>}
    {tab==='options'&&<OptionsTab call={call}/>}
    {tab==='backtest'&&<BacktestTab call={call}/>}

    {tab==='trades'&&<>
      <section className="panel">
        <div className="panel-title"><Activity/> Open trades ({openOrders.length})<button onClick={refresh}><RefreshCw size={14}/> Refresh</button></div>
        <table><thead><tr><th>Signal</th><th>Symbol</th><th>Side</th><th>Sugg. entry</th><th>Act. entry</th><th>Stop-loss</th><th>Target</th><th>Qty</th><th>Risk ₹</th><th>Unrealised P&amp;L</th><th>Status</th></tr></thead>
        <tbody>{openOrders.length?openOrders.map((o,i)=>{
          const tick=ticks[o.instrument_token];
          const ltp=tick?parseFloat(tick.ltp):null;
          const ae=parseFloat(o.actual_entry||o.entry||0);
          const unr=ltp?((ltp-ae)*o.quantity*(o.side==='BUY'?1:-1)):null;
          return <tr key={o.signal_id||i}>
            <td>{o.signal_id}</td><td>{o.symbol}</td><td><span className={o.side==='BUY'?'green-text':'red'}>{o.side}</span></td>
            <td>{o.suggested_entry}</td><td>{o.actual_entry}</td>
            <td>{o.actual_stop_loss}</td><td>{o.actual_target}</td>
            <td>{o.quantity}</td><td>₹{o.risk}</td>
            <td className={unr==null?'':unr>=0?'green-text':'red'}>{unr!=null?`₹${unr.toFixed(2)}`:'—'}</td>
            <td>{o.status}</td>
          </tr>;
        }):<tr><td colSpan="11">No open trades.</td></tr>}</tbody></table>
      </section>
      <section className="panel">
        <div className="panel-title"><Activity/> Closed trades ({closedOrders.length})</div>
        <table><thead><tr><th>Signal</th><th>Symbol</th><th>Side</th><th>Act. entry</th><th>Act. exit</th><th>Gross P&amp;L</th><th>Charges</th><th>Net P&amp;L</th><th>Reason</th></tr></thead>
        <tbody>{closedOrders.length?closedOrders.map((o,i)=><tr key={o.signal_id||i}>
          <td>{o.signal_id}</td><td>{o.symbol}</td><td><span className={o.side==='BUY'?'green-text':'red'}>{o.side}</span></td>
          <td>{o.actual_entry}</td><td>{o.actual_exit??'—'}</td>
          <td className={o.gross_pnl>=0?'green-text':'red'}>{o.gross_pnl!=null?`₹${o.gross_pnl}`:'—'}</td>
          <td>{o.charges??'—'}</td>
          <td className={o.net_pnl>=0?'green-text':'red'}>{o.net_pnl!=null?`₹${o.net_pnl}`:'—'}</td>
          <td>{o.exit_reason||'—'}</td>
        </tr>):<tr><td colSpan="9">No closed trades yet.</td></tr>}</tbody></table>
      </section>
    </>}

    {/* ── SUGGESTED TRADES TAB ── */}
    {tab==='suggestions'&&<>
      <section className="panel">
        <div className="panel-title"><BrainCircuit/> Trade candidates ({candidates.length})
          <button className="secondary" onClick={()=>window.location.assign(`${API}/api/candidates/export`)}>Export CSV</button>
        </div>
        <div className="filter-row">
          <Filter size={14} className="filter-icon"/>
          <input type="text" placeholder="Symbol" value={sfSymbol} onChange={e=>setSfSymbol(e.target.value)}/>
          <select value={sfStatus} onChange={e=>setSfStatus(e.target.value)}>
            <option value="">All statuses</option><option value="PENDING">Pending</option>
            <option value="APPROVED">Approved</option><option value="REJECTED">Rejected</option><option value="WATCHLIST">Watchlist</option>
          </select>
          <select value={sfSide} onChange={e=>setSfSide(e.target.value)}>
            <option value="">All sides</option><option value="BUY">BUY</option><option value="SELL">SELL</option>
          </select>
          <input type="number" placeholder="Min confidence" value={sfConfMin} onChange={e=>setSfConfMin(e.target.value)} style={{width:120}}/>
          <input type="date" value={sfDate} onChange={e=>setSfDate(e.target.value)}/>
          <button className="secondary" onClick={()=>{setSfSymbol('');setSfStatus('');setSfSide('');setSfConfMin('');setSfDate('')}}>Clear</button>
        </div>
        <p className="muted small">Showing {filteredCandidates.length} of {candidates.length}. Candidates auto-generated by strategy engine. All retained in audit ledger.</p>
        <table><thead><tr><th>Symbol</th><th>Strategy</th><th>Side</th><th>Entry</th><th>SL</th><th>Target</th><th>Qty</th><th>Conf.</th><th>Status</th><th>Decision</th></tr></thead>
        <tbody>{filteredCandidates.length?filteredCandidates.map(c=><tr key={c.candidate_id}>
          <td>{c.symbol}<div className="muted small">{c.candidate_id}</div></td>
          <td><span className="strategy-tag">{c.strategy_version}</span></td>
          <td><span className={c.side==='BUY'?'green-text':'red'}>{c.side}</span></td>
          <td>₹{c.entry}</td><td>₹{c.stop_loss}</td><td>₹{c.target}</td>
          <td>{c.quantity||'—'}</td>
          <td><span className={`conf-badge ${c.confidence>=70?'conf-high':c.confidence>=55?'conf-mid':'conf-low'}`}>{c.confidence}%</span></td>
          <td>{c.status}</td>
          <td>{c.status==='PENDING'?<div className="actions">
            <button onClick={()=>decideCandidate(c.candidate_id,'APPROVED')}>Approve</button>
            <button className="secondary" onClick={()=>decideCandidate(c.candidate_id,'WATCHLIST')}>Watch</button>
            <button className="secondary" onClick={()=>decideCandidate(c.candidate_id,'REJECTED')}>Reject</button>
          </div>:c.rationale?<span className="muted small" title={c.rationale}>{c.status}</span>:'—'}</td>
        </tr>):<tr><td colSpan="10">No candidates match current filters. {!status.strategy_enabled&&'Enable the strategy engine on the Dashboard to auto-generate candidates.'}</td></tr>}</tbody></table>
      </section>
    </>}

    {/* ── AUDIT TAB ── */}
    {tab==='audit'&&<>
      <section className="panel">
        <div className="panel-title"><Activity/> Immutable audit ledger
          <div className="actions">
            <button onClick={refresh}><RefreshCw size={14}/> Refresh</button>
            <button className="secondary" onClick={async()=>{try{const v=await call('/api/audit/verify');setNotice(v.valid?`Chain verified: ${v.verified_events} events OK.`:`Chain broken at seq ${v.failed_seq}.`);}catch(e){setError(e.message)}}}>Verify chain</button>
          </div>
        </div>
        <div className="filter-row">
          <Filter size={14} className="filter-icon"/>
          <input type="text" placeholder="Text, entity or actor…" value={afText} onChange={e=>setAfText(e.target.value)}/>
          <select value={afType} onChange={e=>setAfType(e.target.value)}>
            <option value="">All event types</option>
            {auditEventTypes.map(t=><option key={t} value={t}>{t}</option>)}
          </select>
          <input type="date" value={afDate} onChange={e=>setAfDate(e.target.value)}/>
          <button className="secondary" onClick={()=>{setAfText('');setAfType('');setAfDate('')}}>Clear</button>
        </div>
        <p className="muted small">Append-only SQLite + SHA-256 hash chain. Showing {filteredAudit.length} of {audit.length} events.</p>
        <table><thead><tr><th>Seq</th><th>Time (UTC)</th><th>Event</th><th>Actor</th><th>Entity</th><th>Hash</th></tr></thead>
        <tbody>{filteredAudit.length?filteredAudit.map(e=><tr key={e.event_id}>
          <td>{e.seq}</td><td>{e.occurred_at?.slice(0,19).replace('T',' ')}</td><td>{e.event_type}</td>
          <td>{e.actor||'—'}</td><td>{e.entity_id||'—'}</td><td>{e.event_hash?.slice(0,14)}…</td>
        </tr>):<tr><td colSpan="6">No events match filters.</td></tr>}</tbody></table>
      </section>
    </>}

    <footer>Trabot v2.1 · Paper mode · 4-strategy engine (ORB/VWAP/RSI/EMA) · Live execution disabled · Not production-cleared.</footer>
  </div>
}

function Metric({title,value,red}){
  return <div className="metric"><span>{title}</span><strong className={red?'red':''}>{value}</strong></div>
}
