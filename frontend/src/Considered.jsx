import React,{useEffect,useState} from 'react';

const day=d=>new Date(d+'T12:00').toLocaleDateString([],{day:'numeric',month:'short',year:'numeric'});
const colour=r=>r==='TAKEN'?'green':r==='WAITING'||r==='UNDECIDED'?'amber':'';

// The newest trades that were found, with what Trabot (or you) decided and why. `why` says why there may be none.
export function Considered({call,setTab,why}){
  const [show,setShow]=useState('ALL');
  const [size,setSize]=useState(15);
  const [d,setD]=useState(null);
  const [err,setErr]=useState('');
  useEffect(()=>{
    let gone=false;
    const load=()=>call(`/api/decisions/latest?show=${show}&limit=${size}`).then(x=>{if(!gone){setD({...x,show});setErr('')}},e=>{if(!gone) setErr(e.message)});
    load();const t=setInterval(load,30000);
    return()=>{gone=true;clearInterval(t)};
  },[call,show,size]);
  const shown=d?.show===show?d:null;
  return <section className="panel" id="considered">
    <div className="panel-title"><span>Trades considered{shown&&show==='ALL'?` (${shown.total.toLocaleString()}, ${shown.traded} traded, ${shown.waiting} waiting)`:shown?` (${shown.total.toLocaleString()})`:''}</span>
      <div className="actions">
        <select className="mode-select" aria-label="Which decisions" value={show} onChange={e=>{setShow(e.target.value);setSize(15)}}>
          <option value="ALL">All decisions</option><option value="TRADED">Traded</option><option value="NOT_TRADED">Not traded</option></select>
        <button className="secondary" onClick={()=>setTab('decisions')}>How they turned out</button>
      </div></div>
    <p className="muted small">Every potential trade Trabot found in the last year, whether it traded it or not, and the reason.</p>
    {err&&<div className="error" role="alert">The decisions couldn't be loaded: {err}</div>}
    {shown&&shown.rows.length===0&&<div className="muted"><p>{show==='ALL'?'None yet. Trabot looks for trades after each market closes.':'None.'}</p>{why}</div>}
    {shown?.rows.length>0&&<div className="table-wrap"><table><thead><tr><th>Session</th><th>Name</th><th>Why it was found</th><th>Decision and reason</th></tr></thead>
      <tbody>{shown.rows.map(r=><tr key={r.id}><td>{day(r.session_day)}</td><td><b>{r.symbol}</b> {r.real&&<span className="pill red">Real money</span>}<div className="muted small">{r.source}</div></td>
        <td className="why">{r.why||r.rule||'—'}</td><td><span className={'pill '+colour(r.reason)}>{r.reason_label}</span>{r.note&&<div className="muted small">{r.note}</div>}</td></tr>)}</tbody></table></div>}
    {shown&&shown.total>shown.rows.length&&size<500&&<button className="secondary" onClick={()=>setSize(Math.min(500,size+50))}>Show more</button>}
  </section>;
}
