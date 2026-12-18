import React,{useState} from 'react';
import {LineChart,Line,XAxis,YAxis,Tooltip,ResponsiveContainer,ReferenceLine} from 'recharts';

const inr=n=>(n<0?'-':'')+'₹'+Math.abs(Number(n)||0).toLocaleString('en-IN',{maximumFractionDigits:0});
const pct=n=>n==null?'—':(n*100).toFixed(0)+'%';

function Stats({title,s}){
  if(!s||!s.trades) return <div className="bt-card"><h4>{title}</h4><p className="muted small">{s?.note||'No trades'}</p></div>;
  const pos=s.net_pnl>=0;
  return <div className="bt-card"><h4>{title}</h4>
    <div className={'bt-big '+(pos?'up':'down')}>{inr(s.net_pnl)} <span className="muted small">({s.return_pct}%)</span></div>
    <div className="kv"><span>Trades · win rate</span><b>{s.trades} · {pct(s.win_rate)}</b></div>
    <div className="kv"><span>Expectancy / trade</span><b className={s.expectancy_per_trade<0?'red':''}>{inr(s.expectancy_per_trade)}</b></div>
    <div className="kv"><span>Profit factor</span><b>{s.profit_factor??'—'}</b></div>
    <div className="kv"><span>Max drawdown</span><b className="red">{inr(s.max_drawdown)}</b></div>
    <div className="kv"><span>Costs paid</span><b>{inr(s.costs)}</b></div>
    {s.sample_warning&&<p className="muted small warn">⚠ {s.sample_warning}</p>}
  </div>;
}

function parseCsv(text){
  const lines=text.trim().split(/\r?\n/);const h=lines[0].toLowerCase().split(',').map(x=>x.trim());
  const ix=n=>h.indexOf(n);
  return lines.slice(1).map(l=>{const c=l.split(',');return [c[ix('timestamp')],+c[ix('open')],+c[ix('high')],+c[ix('low')],+c[ix('close')],+(c[ix('volume')]||0)]});
}

export function BacktestTab({call}){
  const [f,setF]=useState({symbols:'RELIANCE',keys:'RELIANCE=NSE_EQ|INE002A01018',from:'',to:'',strategy:'ALL',capital:100000,slip:2});
  const [csv,setCsv]=useState(null);
  const [res,setRes]=useState(null);const [busy,setBusy]=useState(false);const [err,setErr]=useState('');
  const set=(k,v)=>setF(p=>({...p,[k]:v}));
  async function run(){
    setBusy(true);setErr('');
    try{
      const body={strategy:f.strategy,capital:Number(f.capital),slippage_bps:Number(f.slip)};
      if(csv) body.candles={[csv.symbol]:csv.rows};
      else{
        body.symbols=f.symbols.split(',').map(s=>s.trim()).filter(Boolean);
        body.instrument_keys=Object.fromEntries(f.keys.split('\n').map(l=>l.split('=').map(x=>x.trim())).filter(p=>p.length===2));
        if(f.from) body.from_date=f.from; if(f.to) body.to_date=f.to;
      }
      setRes(await call('/api/backtest/run','POST',body));
    }catch(e){setErr(e.message);setRes(null)}
    setBusy(false);
  }
  function onFile(e){
    const file=e.target.files[0];if(!file) return;
    const r=new FileReader();r.onload=()=>setCsv({symbol:file.name.replace(/\.csv$/i,'').toUpperCase(),rows:parseCsv(r.result)});r.readAsText(file);
  }
  let eq=0;const curve=(res?.trades||[]).map((t,i)=>({i:i+1,eq:Math.round(eq+=t.net)}));
  return <>
    <section className="panel">
      <div className="panel-title"><span>Backtest — replays the live strategy code on history</span></div>
      <p className="muted small">Signal on bar close → fill next bar open ± slippage · stop assumed first when both hit · NSE intraday costs applied · flat by 15:15 · chronological in/out-of-sample split. A good backtest is evidence, not a promise.</p>
      <div className="opt-form">
        <label>Strategy<select value={f.strategy} onChange={e=>set('strategy',e.target.value)}>{['ALL','ORB','VWAP','RSI','MOMENTUM'].map(s=><option key={s}>{s}</option>)}</select></label>
        <label>Capital ₹<input type="number" value={f.capital} onChange={e=>set('capital',e.target.value)}/></label>
        <label>Slippage (bps)<input type="number" value={f.slip} onChange={e=>set('slip',e.target.value)}/></label>
        <label>From<input type="date" value={f.from} onChange={e=>set('from',e.target.value)}/></label>
        <label>To<input type="date" value={f.to} onChange={e=>set('to',e.target.value)}/></label>
        <label>…or CSV (timestamp,open,high,low,close,volume)<input type="file" accept=".csv" onChange={onFile}/></label>
      </div>
      {!csv&&<div className="opt-form">
        <label>Symbols (comma)<input value={f.symbols} onChange={e=>set('symbols',e.target.value)}/></label>
        <label style={{gridColumn:'span 2'}}>Upstox instrument keys (SYMBOL=KEY per line)<textarea rows="2" value={f.keys} onChange={e=>set('keys',e.target.value)}/></label>
      </div>}
      {csv&&<p className="small">Using CSV <b>{csv.symbol}</b> · {csv.rows.length} bars <button className="secondary" onClick={()=>setCsv(null)}>clear</button></p>}
      <button onClick={run} disabled={busy}>{busy?'Running…':'Run backtest'}</button>
      {err&&<div className="error">{err}</div>}
    </section>
    {res&&<>
      <section className="bt-grid">
        <Stats title="Overall" s={res.overall}/><Stats title="In-sample (first 60%)" s={res.in_sample}/><Stats title="Out-of-sample (last 40%)" s={res.out_of_sample}/>
      </section>
      {curve.length>1&&<section className="panel"><div className="panel-title"><span>Cumulative net P&L by trade</span></div>
        <div style={{height:220}}><ResponsiveContainer><LineChart data={curve}><XAxis dataKey="i" hide/><YAxis width={60} tickFormatter={v=>inr(v)}/><Tooltip formatter={v=>inr(v)}/><ReferenceLine y={0} stroke="#64748b"/><Line type="monotone" dataKey="eq" stroke="#60a5fa" dot={false} strokeWidth={2}/></LineChart></ResponsiveContainer></div></section>}
      <section className="panel"><div className="panel-title"><span>By strategy</span></div>
        <table><thead><tr><th>Strategy</th><th>Trades</th><th>Win</th><th>Net</th><th>PF</th><th>Expectancy</th></tr></thead>
        <tbody>{Object.entries(res.by_strategy).map(([k,s])=><tr key={k}><td>{k}</td><td>{s.trades}</td><td>{pct(s.win_rate)}</td><td className={s.net_pnl<0?'red':''}>{inr(s.net_pnl)}</td><td>{s.profit_factor??'—'}</td><td>{inr(s.expectancy_per_trade)}</td></tr>)}</tbody></table>
        <p className="muted small">{res.filtered_signals} signals dropped by quality filters. {res.disclaimer}</p></section>
    </>}
  </>;
}
