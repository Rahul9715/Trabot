import React,{useEffect,useState} from 'react';

const VIEWS=['auto','bullish','bearish','neutral','volatile'];
const START={underlying:'NIFTY',view:'auto',lots:1,max_risk:'',min_pop:40};
const REFUSED={illiquid:'had too few buyers and sellers',risk_budget:'could lose more than your limit',low_pop:'had too low a chance of profit',negative_ev:'were expected to lose money after charges',unbounded:'had no limit on the loss'};
const inr=n=>'₹'+Number(n).toLocaleString('en-IN',{maximumFractionDigits:0});

export function Sources({sources}){
  if(!sources||!sources.length) return null;
  return <details className="sources"><summary>{sources.length} SearXNG sources</summary>
    <ol>{sources.filter(s=>/^https?:\/\//i.test(s.url)).map(s=><li key={s.ref}><a href={s.url} target="_blank" rel="noreferrer">{s.title||s.url}</a>
      <span className="muted small"> · {s.published||'date n/a'} · {s.engine}</span></li>)}</ol></details>;
}

export function OptionsTab({call}){
  const [f,setF]=useState(START);
  const [res,setRes]=useState(null);
  const [busy,setBusy]=useState(false);
  const [err,setErr]=useState('');
  const [names,setNames]=useState(['NIFTY','BANKNIFTY','FINNIFTY','MIDCPNIFTY']);
  useEffect(()=>{call('/api/setups').then(({current:{analyser:a}})=>setF(p=>({...p,lots:a.lots,max_risk:a.max_risk??'',min_pop:Math.round(a.min_pop*100)}))).catch(()=>{});},[]);
  useEffect(()=>{call('/api/scanner/underlyings').then(r=>setNames(r.underlyings)).catch(()=>{});},[]);
  const set=(k,v)=>setF(p=>({...p,[k]:v}));
  const problem=!(Number.isInteger(Number(f.lots))&&Number(f.lots)>=1&&Number(f.lots)<=50)?'Lots must be a whole number from 1 to 50.'
    :f.max_risk!==''&&!(Number(f.max_risk)>0)?'The largest loss must be more than 0, or blank.'
    :f.min_pop===''||!(Number(f.min_pop)>=0&&Number(f.min_pop)<=100)?'The lowest chance of profit must be from 0 to 100.':'';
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
      <p className="muted small">Finds option trades whose loss is limited from the start, and ranks them by the average result expected after charges. It only analyses and never places a trade. The Scanner trades options on paper. Your last numbers are kept, and saved with your setups on the Dashboard.</p>
      <div className="opt-form">
        <label>Stock or index<input list="option-names" value={f.underlying} onChange={e=>set('underlying',e.target.value.toUpperCase().trim())}/>
          <datalist id="option-names">{names.map(u=><option key={u} value={u}/>)}</datalist></label>
        <label>View<select value={f.view} onChange={e=>set('view',e.target.value)}>{VIEWS.map(v=><option key={v}>{v}</option>)}</select></label>
        <label>Lots (more lots, larger loss)<input type="number" min="1" value={f.lots} onChange={e=>set('lots',e.target.value)}/></label>
        <label>Most you accept to lose, ₹ (blank = your Scanner limit)<input type="number" value={f.max_risk} onChange={e=>set('max_risk',e.target.value)}/></label>
        <label>Lowest chance of profit, %<input type="number" value={f.min_pop} onChange={e=>set('min_pop',e.target.value)}/></label>
        <button onClick={run} disabled={busy||!!problem}>{busy?'Analysing…':'Find trades'}</button>
        <button className="secondary" onClick={()=>setF({...START,underlying:f.underlying})}>Reset to defaults</button>
      </div>
      {(problem||err)&&<div className="error" role="alert">{problem||err}</div>}
    </section>
    {res&&<section className="panel">
      <div className="panel-title"><span>{res.underlying} · {res.expiry} · price {res.spot} · expected yearly movement {res.atm_iv&&(res.atm_iv*100).toFixed(1)}%</span></div>
      <p className="muted small">View: <b>{res.view}</b> ({res.view_reason}).</p>
      {Object.values(res.rejected||{}).some(v=>v>0)&&<p className="muted small">Left out: {Object.entries(res.rejected).filter(([,v])=>v>0).map(([k,v])=>`${v} ${REFUSED[k]||k}`).join('; ')}.</p>}
      {!res.ok&&<div className="error">{res.error}</div>}
      {res.ok&&res.results.length===0&&<p>No trade is good enough now. That is a normal answer, so there's no need to loosen the numbers to get one.</p>}
      <div className="opt-grid">{res.results.map((r,i)=><div className="opt-card" key={i}>
        <div className="opt-head"><b>{r.strategy}</b><span className="pill green">{(r.pop*100).toFixed(0)}% chance of profit</span></div>
        <table><tbody>{r.legs.map((l,j)=><tr key={j}><td className={l.action==='BUY'?'':'red'}>{l.action}</td><td>{l.strike} {l.type}</td><td>₹{l.price}</td></tr>)}</tbody></table>
        <div className="kv"><span>Most it can make</span><b>{inr(r.max_profit)}</b></div>
        <div className="kv"><span>Most it can lose</span><b className="red">{inr(r.max_loss)}</b></div>
        <div className="kv"><span>Average result expected after charges</span><b>{inr(r.ev)}</b></div>
        <div className="kv"><span>Largest gain for each ₹1 of largest loss</span><b>{r.return_on_risk}</b></div>
        <div className="kv"><span>Breaks even at</span><b>{r.breakevens.join(' / ')}</b></div>
        <div className="kv"><span>Δ / θ per day / vega</span><b>{r.net_greeks_per_unit.delta} / {r.net_greeks_per_unit.theta_day} / {r.net_greeks_per_unit.vega_pt}</b></div>
      </div>)}</div>
      <ul className="muted small">{(res.notes||[]).map((n,i)=><li key={i}>{n}</li>)}</ul>
    </section>}
  </>;
}
