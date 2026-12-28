import React,{useEffect,useState} from 'react';

const pct=n=>n==null?'—':`${n<0?'−':n>0?'+':''}${Math.abs(n).toFixed(1)}%`;
const fall=n=>n==null?'—':n.toFixed(1)+'%';
const VERDICT={
  COLLECTING:['Too early to tell',''],
  BEHIND:['Behind holding','red'],
  UNPROVEN:['Could be luck',''],
  AHEAD:['Ahead of holding','green-text'],
};

export function StockScore({call}){
  const [markets,setMarkets]=useState(null);
  const [err,setErr]=useState('');
  useEffect(()=>{
    const load=()=>call('/api/stocks/score').then(r=>{setMarkets(r.markets);setErr('');}).catch(e=>setErr(e.message));
    load();const t=setInterval(load,60000);return()=>clearInterval(t);
  },[]);
  return <section className="panel">
    <div className="panel-title"><span>Is it beating buy-and-hold?</span><span className="pill">Paper results</span></div>
    {err&&<div className="error" role="alert">{err}</div>}
    {!markets?!err&&<p className="muted">Loading…</p>:
    <div className="table-wrap"><table>
      <thead><tr><th>Market</th><th>Result</th><th>Desk after costs</th><th>Holding the watchlist</th><th>Worst fall, desk / holding</th><th>Confidence it's not luck</th><th>Evidence so far</th></tr></thead>
      <tbody>{markets.map(m=>{const [label,tone]=VERDICT[m.verdict];return <tr key={m.market}>
        <td><b>{m.market==='IN'?'India':'US'}</b></td>
        <td className={tone}><b>{label}</b></td>
        <td>{pct(m.return_pct)}</td><td>{pct(m.hold_return_pct)}</td>
        <td>{fall(m.max_drawdown_pct)} / {fall(m.hold_max_drawdown_pct)}</td>
        <td>{m.confidence==null?'—':Math.floor(m.confidence*100)+'%'}<div className="muted small">needs {m.needs.confidence*100}%</div></td>
        <td>{m.days} sessions, {m.trades} closed trades<div className="muted small">needs {m.needs.days} and {m.needs.trades}</div></td>
      </tr>})}</tbody></table></div>}
    <p className="muted small">Holding means an equal amount in every watchlist stock, before costs and dividends. This describes past paper results. It doesn't predict future ones.</p>
  </section>;
}
