import React,{useEffect,useState} from 'react';

const VIEWS=['auto','bullish','bearish','neutral','volatile'];
const inr=n=>'₹'+Number(n).toLocaleString('en-IN',{maximumFractionDigits:0});

export function Sources({sources}){
  if(!sources||!sources.length) return null;
  return <details className="sources"><summary>{sources.length} SearXNG sources</summary>
    <ol>{sources.filter(s=>/^https?:\/\//i.test(s.url)).map(s=><li key={s.ref}><a href={s.url} target="_blank" rel="noreferrer">{s.title||s.url}</a>
      <span className="muted small"> · {s.published||'date n/a'} · {s.engine}</span></li>)}</ol></details>;
}

export function OptionsTab({call}){
  const [f,setF]=useState({underlying:'NIFTY',view:'auto',lots:1,max_risk:'',min_pop:30});
  const [res,setRes]=useState(null);
  const [busy,setBusy]=useState(false);
  const [err,setErr]=useState('');
  const [names,setNames]=useState(['NIFTY','BANKNIFTY','FINNIFTY','MIDCPNIFTY']);
  useEffect(()=>{call('/api/scanner/underlyings').then(r=>setNames(r.underlyings)).catch(()=>{});},[]);
  const set=(k,v)=>setF(p=>({...p,[k]:v}));
  const problem=!(Number.isInteger(Number(f.lots))&&Number(f.lots)>=1&&Number(f.lots)<=50)?'Lots must be a whole number from 1 to 50.'
    :f.max_risk!==''&&!(Number(f.max_risk)>0)?'The largest loss must be more than 0, or blank.'
    :f.min_pop===''||!(Number(f.min_pop)>=0&&Number(f.min_pop)<=100)?'The lowest chance of profit (POP) must be from 0 to 100.':'';
  async function run(){
    setBusy(true);setErr('');
    try{
      const body={underlying:f.underlying,view:f.view,lots:Number(f.lots),min_pop:Number(f.min_pop)/100};
      if(f.max_risk!=='') body.max_risk=Number(f.max_risk);
      setRes(await call('/api/options/analyze','POST',body));
    }catch(e){setErr(e.message);setRes(null);}
    setBusy(false);
  }
  return <>
    <section className="panel">
      <div className="panel-title"><span>Options strategy analyser</span></div>
      <p className="muted small">Defined-risk structures only (no naked shorts). Ranked by expected value after estimated charges within your risk budget. Analysis only — no orders are placed.</p>
      <div className="opt-form">
        <label>Stock or index<input list="option-names" value={f.underlying} onChange={e=>set('underlying',e.target.value.toUpperCase().trim())}/>
          <datalist id="option-names">{names.map(u=><option key={u} value={u}/>)}</datalist></label>
        <label>View<select value={f.view} onChange={e=>set('view',e.target.value)}>{VIEWS.map(v=><option key={v}>{v}</option>)}</select></label>
        <label>Lots<input type="number" min="1" value={f.lots} onChange={e=>set('lots',e.target.value)}/></label>
        <label>Max loss ₹ (blank = your Scanner limit)<input type="number" value={f.max_risk} onChange={e=>set('max_risk',e.target.value)}/></label>
        <label>Min POP %<input type="number" value={f.min_pop} onChange={e=>set('min_pop',e.target.value)}/></label>
        <button onClick={run} disabled={busy||!!problem}>{busy?'Analysing…':'Analyse chain'}</button>
      </div>
      {(problem||err)&&<div className="error" role="alert">{problem||err}</div>}
    </section>
    {res&&<section className="panel">
      <div className="panel-title"><span>{res.underlying} · {res.expiry} · spot {res.spot} · ATM IV {res.atm_iv&&(res.atm_iv*100).toFixed(1)}%</span></div>
      <p className="muted small">View: <b>{res.view}</b> ({res.view_reason}). Rejected: {Object.entries(res.rejected||{}).map(([k,v])=>`${k} ${v}`).join(' · ')}</p>
      {!res.ok&&<div className="error">{res.error}</div>}
      {res.ok&&res.results.length===0&&<p>No structure passed the liquidity, risk-budget, POP and positive-EV filters. That is a valid answer — do not force a trade.</p>}
      <div className="opt-grid">{res.results.map((r,i)=><div className="opt-card" key={i}>
        <div className="opt-head"><b>{r.strategy}</b><span className="pill green">POP {(r.pop*100).toFixed(0)}%</span></div>
        <table><tbody>{r.legs.map((l,j)=><tr key={j}><td className={l.action==='BUY'?'':'red'}>{l.action}</td><td>{l.strike} {l.type}</td><td>₹{l.price}</td></tr>)}</tbody></table>
        <div className="kv"><span>Max profit</span><b>{inr(r.max_profit)}</b></div>
        <div className="kv"><span>Max loss</span><b className="red">{inr(r.max_loss)}</b></div>
        <div className="kv"><span>EV after charges</span><b>{inr(r.ev)}</b></div>
        <div className="kv"><span>Reward : risk</span><b>{r.return_on_risk}</b></div>
        <div className="kv"><span>Breakevens</span><b>{r.breakevens.join(' / ')}</b></div>
        <div className="kv"><span>Δ / θ per day / vega</span><b>{r.net_greeks_per_unit.delta} / {r.net_greeks_per_unit.theta_day} / {r.net_greeks_per_unit.vega_pt}</b></div>
      </div>)}</div>
      <ul className="muted small">{(res.notes||[]).map((n,i)=><li key={i}>{n}</li>)}</ul>
    </section>}
  </>;
}
