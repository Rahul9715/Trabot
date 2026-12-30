import React,{useCallback,useEffect,useState} from 'react';
import {AlertTriangle} from 'lucide-react';
import {call} from './api.js';
import {AuditTab} from './Audit.jsx';
import {Dashboard} from './Dashboard.jsx';
import {DecisionsTab} from './Decisions.jsx';
import {OptionsTab} from './Options.jsx';
import {ScannerTab} from './Scanner.jsx';
import {StocksTab} from './Stocks.jsx';
import {country} from './format.js';

const TABS=[
  {id:'dashboard',label:'Dashboard'},
  {id:'stocks',label:'Stocks'},
  {id:'scanner',label:'Scanner'},
  {id:'decisions',label:'Decisions'},
  {id:'options',label:'Options'},
  {id:'audit',label:'Audit Ledger'},
];

// Each build has its own script name, so a page left open through an update can tell that it is old.
const SCRIPT=document.querySelector('script[type="module"][src]')?.getAttribute('src');
async function isOutdated(){
  try{
    const page=await fetch('/',{cache:'no-store'});
    const html=page.ok?await page.text():'';
    return !!SCRIPT&&html.includes('id="root"')&&!html.includes(SCRIPT);
  }catch{return false}
}

export default function App(){
  const [tab,setTab]=useState('dashboard');
  const [status,setStatus]=useState({});
  const [offline,setOffline]=useState(false);
  const [outdated,setOutdated]=useState(false);
  const [error,setError]=useState('');
  const [notice,setNotice]=useState('');
  const [theme,setTheme]=useState(()=>localStorage.getItem('nse-theme')||'dark');

  const refresh=useCallback(async()=>{
    try{setStatus(await call('/api/status'));setOffline(false);}catch{setOffline(true)}
  },[]);
  useEffect(()=>{document.documentElement.dataset.theme=theme;localStorage.setItem('nse-theme',theme)},[theme]);
  useEffect(()=>{refresh();const t=setInterval(refresh,2500);return()=>clearInterval(t)},[refresh]);
  useEffect(()=>{
    const check=async()=>{if(await isOutdated())setOutdated(true)};
    check();
    const t=setInterval(check,60000);
    window.addEventListener('focus',check);
    return()=>{clearInterval(t);window.removeEventListener('focus',check)};
  },[]);
  function open(id){setTab(id);setError('');setNotice('');window.scrollTo(0,0)}

  const live=status.live_orders_enabled;
  return <div className="shell">
    <header>
      <div>
        <div className="eyebrow">INDIAN AND US STOCKS · NSE OPTIONS · SOURCE-BACKED RESEARCH</div>
        <h1><span className="brand-mark">T</span>Trabot</h1>
        <p>Paper money until you switch a market to real money in the Stocks tab</p>
      </div>
      <div className="header-right">
        <div className="exec-switch">
          <span className="exec-label">Mode</span>
          <button className={`exec-btn${status.desks&&!live?' active':''}`} title="Change this in the Stocks tab" onClick={()=>open('stocks')}>Paper money</button>
          <button className={`exec-btn exec-btn-live${live?' active':''}`} title="Change this in the Stocks tab" onClick={()=>open('stocks')}>Real money</button>
        </div>
        <button className="secondary" onClick={()=>setTheme(theme==='dark'?'light':'dark')}>{theme==='dark'?'☀ Light':'☾ Dark'}</button>
        {status.desks&&<span className={`pill ${live?'red':'green'}`}>{live?`REAL MONEY: ${status.live_markets.map(m=>country(m).toUpperCase()).join(' + ')}`:'PAPER MODE'}</span>}
        {status.desks?.some(d=>d.halted)&&<span className="pill red">HALTED</span>}
      </div>
    </header>

    <nav className="tab-bar">
      {TABS.map(t=><button key={t.id} className={`tab-btn${tab===t.id?' active':''}`} onClick={()=>open(t.id)}>{t.label}</button>)}
    </nav>

    {outdated&&<div className="notice" role="status">Trabot was updated, and this page is from the older version. <button onClick={()=>window.location.reload()}>Load the new version</button></div>}
    {offline&&<div className="error" role="alert"><AlertTriangle size={16}/>Trabot isn't answering. This page may be out of date.</div>}
    {error&&<div className="error" role="alert"><AlertTriangle size={16}/>{error}</div>}
    {notice&&<div className="notice" role="status">{notice}</div>}

    {tab==='dashboard'&&<Dashboard call={call} status={status} refresh={refresh} setTab={open} setError={setError} setNotice={setNotice}/>}
    {tab==='stocks'&&<StocksTab call={call}/>}
    {tab==='scanner'&&<ScannerTab call={call}/>}
    {tab==='decisions'&&<DecisionsTab call={call}/>}
    {tab==='options'&&<OptionsTab call={call}/>}
    {tab==='audit'&&<AuditTab call={call} setError={setError} setNotice={setNotice}/>}

    <footer>Trabot v2.2 · Only the stock desk can place real orders, and only after you switch it to real money · Not production-cleared.</footer>
  </div>
}
