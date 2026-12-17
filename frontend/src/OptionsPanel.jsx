import React,{useEffect,useState} from 'react';

// Paper-only options strategies: debit spreads, breakout option buying,
// event straddles/strangles and hedged credit spreads.
const STRATS=[['DEBIT_SPREAD','Debit spreads'],['BREAKOUT_BUY','Breakout option buying'],
              ['EVENT_STRADDLE','Event straddles'],['CREDIT_SPREAD','Hedged credit spreads']];
const inr=v=>v==null?'—':'₹'+Number(v).toLocaleString('en-IN',{maximumFractionDigits:2});

export default function OptionsPanel({api}){
  const [cfg,setCfg]=useState(null);
  const [cands,setCands]=useState([]);
  const [evts,setEvts]=useState([]);
  const [view,setView]=useState('');
  const [ev,setEv]=useState({underlying:'NIFTY',name:'',date:''});
  const [msg,setMsg]=useState('');
  const [err,setErr]=useState('');

  const call=async(path,method='GET',body)=>{
    const r=await fetch(api+path,{method,headers:{'Content-Type':'application/json'},...(body!==undefined?{body:JSON.stringify(body)}:{})});
    const j=await r.json().catch(()=>({}));
    if(!r.ok) throw new Error(typeof j.detail==='string'?j.detail:JSON.stringify(j.detail||j));
    return j;
  };
  const load=async()=>{try{
    const [c,l,e]=await Promise.all([call('/api/options/config'),call('/api/options/candidates'),call('/api/options/events')]);
    setCfg(c);setCands(l);setEvts(e);
  }catch(e){setErr(e.message)}};
  useEffect(()=>{load();const t=setInterval(load,10000);return()=>clearInterval(t)},[]);

  const act=async(fn,ok)=>{setErr('');setMsg('');try{await fn();if(ok)setMsg(ok);await load()}catch(e){setErr(e.message)}};
  if(!cfg) return <section className="panel"><div className="panel-title">Options strategies (paper)</div>{err&&<div className="error">{err}</div>}</section>;

  return <>
    <section className="panel">
      <div className="panel-title">Options strategies — paper only</div>
      {err&&<div className="error">{err}</div>}
      {msg&&<p className="muted">{msg}</p>}
      <p className="muted small">
        Data: {cfg.data_connected?'Upstox option chain connected':'not connected (set UPSTOX_ACCESS_TOKEN). Every candidate is blocked; nothing is estimated.'}
        {' · '}Per-trade limit {inr(cfg.limits.max_risk_per_trade)} · Daily loss cap {inr(cfg.limits.max_daily_loss)} · Capital in options {inr(cfg.capital_in_use)}
      </p>
      <div className="actions" style={{display:'flex',gap:8,flexWrap:'wrap',alignItems:'center'}}>
        <label><input type="checkbox" checked={cfg.enabled} onChange={e=>act(()=>call('/api/options/config','PATCH',{enabled:e.target.checked}))}/> Auto-scan every {cfg.scan_interval_seconds}s</label>
        {STRATS.map(([k,l])=><label key={k}><input type="checkbox" checked={!!cfg.strategies[k]}
          onChange={e=>act(()=>call('/api/options/config','PATCH',{strategies:{[k]:e.target.checked}}))}/> {l}</label>)}
        <select value={view} onChange={e=>setView(e.target.value)}>
          <option value="">View from price trend</option><option value="BULLISH">Bullish</option><option value="BEARISH">Bearish</option>
        </select>
        <button onClick={()=>act(()=>call('/api/options/scan','POST',{view:view||null}),'Scan finished.')}>Scan now</button>
      </div>
      <p className="muted small">Full-auto mode paper-executes candidates that pass every check. Semi-auto waits for your click. Naked short options are never allowed.</p>
    </section>

    <section className="panel">
      <div className="panel-title">Events for straddles</div>
      <div style={{display:'flex',gap:8,flexWrap:'wrap'}}>
        <input value={ev.underlying} onChange={e=>setEv({...ev,underlying:e.target.value})} placeholder="NIFTY"/>
        <input value={ev.name} onChange={e=>setEv({...ev,name:e.target.value})} placeholder="Event, e.g. RBI policy"/>
        <input type="date" value={ev.date} onChange={e=>setEv({...ev,date:e.target.value})}/>
        <button onClick={()=>act(()=>call('/api/options/events','POST',ev),'Event added.')}>Add event</button>
      </div>
      <table><tbody>{evts.map((e,i)=><tr key={i}><td>{e.underlying}</td><td>{e.name}</td><td>{e.date}</td>
        <td><button className="secondary" onClick={()=>act(()=>call('/api/options/events/'+i,'DELETE'))}>Remove</button></td></tr>)}</tbody></table>
    </section>

    <section className="panel">
      <div className="panel-title">Options candidates</div>
      <table><thead><tr><th>Strategy</th><th>Legs</th><th>Lots × size</th><th>Max loss (incl. costs)</th><th>Max profit (net)</th>
        <th>Break-even</th><th>Capital / margin</th><th>Costs (round trip)</th><th>Status</th><th></th></tr></thead>
      <tbody>{cands.length?cands.map(c=><tr key={c.candidate_id}>
        <td><strong>{c.strategy}</strong><div className="muted small">{c.underlying} {c.expiry||''} {c.view||''}</div></td>
        <td>{c.legs.length?c.legs.map((l,i)=><div key={i}>{l.side} {l.strike} {l.option_type} @ {l.premium??'—'}</div>):'—'}</td>
        <td>{c.lots?`${c.lots} × ${c.lot_size}`:'—'}</td>
        <td>{inr(c.max_loss_incl_costs)}{c.strategy==='BREAKOUT_BUY'&&c.risk_rupees!=null&&<div className="muted small">Stop risk {inr(c.risk_rupees)}</div>}</td>
        <td>{c.unlimited_profit?'Unlimited':inr(c.max_profit_net_of_costs)}</td>
        <td>{c.break_evens?.length?c.break_evens.join(' / '):'—'}</td>
        <td>{inr(c.required_capital)}<div className="muted small">{c.margin?(c.margin.verified?'verified':'unverified'):''}</div></td>
        <td>{inr(c.costs?.round_trip_total)}</td>
        <td>{c.status}{(c.block_reasons?.length||c.risk_check?.reasons?.length)?
          <ul className="muted small">{[...(c.block_reasons||[]),...(c.risk_check?.reasons||[])].map((r,i)=><li key={i}>{r}</li>)}</ul>:null}</td>
        <td>{c.status==='PENDING'&&<>
          <button disabled={!c.risk_check?.passed} onClick={()=>act(()=>call(`/api/options/candidates/${c.candidate_id}/paper-execute`,'POST'),'Paper position opened.')}>Paper execute</button>
          <button className="secondary" onClick={()=>act(()=>call(`/api/options/candidates/${c.candidate_id}/reject`,'POST'))}>Reject</button></>}</td>
      </tr>):<tr><td colSpan="10">No options candidates yet. Press Scan now.</td></tr>}</tbody></table>
    </section>
  </>;
}
