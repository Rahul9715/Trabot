import React,{useEffect,useState} from 'react';
import {FlaskConical,Globe} from 'lucide-react';
import {Sources} from './Options.jsx';
import {when} from './format.js';

export function ResearchPanels({call,status,refresh,setError,setNotice}){
  const [brief,setBrief]=useState('');
  const [context,setContext]=useState('');
  const [busy,setBusy]=useState(false);
  const [f,setF]=useState({asset_class:'both',region:'',instruments:'',horizon:'intraday',question:''});
  const [found,setFound]=useState(null);
  const set=k=>e=>setF(p=>({...p,[k]:e.target.value}));
  useEffect(()=>{call('/api/intelligence/latest').then(r=>setBrief(r.brief||'')).catch(()=>{})},[call,status.intelligence_updated_at]);
  async function run(step){
    setBusy(true);setError('');setNotice('');
    try{await step()}catch(e){setError(e.message)}finally{setBusy(false)}
  }
  const refreshNews=()=>run(async()=>{const r=await call('/api/intelligence/refresh','POST',{extra_context:context});setBrief(r.brief);setNotice('Global news updated.');await refresh();});
  const research=()=>run(async()=>{
    const r=await call('/api/research','POST',{...f,question:f.question||'Identify regime, risks, and candidate setups. Do not invent prices.',market_context:'Multi-asset research request from dashboard.'});
    setFound(r);setNotice(r.mode==='SOURCES_ONLY'?'Found these sources. No AI key is set, so there is no summary.':'Research complete.');});
  return <>
    <section className="panel research">
      <div className="panel-title"><Globe/> Global geopolitics &amp; market intelligence
        <button onClick={refreshNews} disabled={busy}>Refresh</button>
      </div>
      {status.ai_provider&&<div className="provider-tag">Provider: {status.ai_provider}{status.ai_model?` · ${status.ai_model}`:''}{status.web_search?' · Web search enabled':''}</div>}
      <textarea aria-label="Extra context" value={context} onChange={e=>setContext(e.target.value)} placeholder="Optional context, watchlist, or specific concerns…" rows="3"/>
      {brief?<pre className="research-output">{brief}</pre>:<p className="muted">No brief yet. The first one arrives within a few minutes of a start.</p>}
      {status.intelligence_status==='ERROR'&&<p className="red small">The last refresh failed: {status.last_error}. It tries again by itself.</p>}
      <div className="muted small">Last refresh: {status.intelligence_updated_at?`${when(status.intelligence_updated_at)} your time`:'never'} · By itself every 15 min around Indian and US market hours, about every 50 min otherwise</div>
    </section>

    <section className="panel">
      <div className="panel-title"><FlaskConical/> Multi-asset research <button onClick={research} disabled={busy}>{busy?'Running…':'Run research'}</button></div>
      <div className="research-form">
        <div className="research-field"><label>Asset class<select value={f.asset_class} onChange={set('asset_class')}>
          <option value="both">Equities, commodities &amp; currencies</option><option value="equities">Equities</option><option value="commodities">Commodities</option><option value="currencies">Currencies / FX</option></select></label></div>
        <div className="research-field"><label>Region or venues<input value={f.region} onChange={set('region')} placeholder="e.g. India NSE"/></label></div>
        <div className="research-field"><label>Instruments (comma-separated)<input value={f.instruments} onChange={set('instruments')} placeholder="e.g. RELIANCE,TCS"/></label></div>
        <div className="research-field"><label>Horizon<select value={f.horizon} onChange={set('horizon')}>
          <option value="intraday">Intraday</option><option value="swing">Swing</option><option value="position">Position</option></select></label></div>
      </div>
      <label className="research-question-label">Research question<textarea value={f.question} onChange={set('question')} placeholder="e.g. What are key risks for Indian IT stocks this week?" rows="3"/></label>
      {found&&<><pre className="research-output">{found.research}</pre><Sources sources={found.sources}/></>}
    </section>
  </>;
}
