import React,{useEffect,useState} from 'react';
import {ShieldCheck} from 'lucide-react';
import {Result,number} from './SettingsForm.jsx';

const when=t=>new Date(t).toLocaleString([],{weekday:'short',day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'});

export function StopLossPanel({books,...rest}){
  if(!books) return null;
  return <section className="panel">
    <div className="panel-title"><ShieldCheck/> Stop-loss</div>
    <p className="muted">A trade is closed once its price falls this far below its highest price since the purchase. If the strategy's own stop is closer, that one is used.
      The stop follows the price up and never moves down. It covers the Stocks tab. Scanner trades have their own stops.</p>
    {books.map(b=><BookRow key={b.book} b={b} {...rest}/>)}
  </section>;
}

function BookRow({b,call,refresh}){
  const real=b.book==='LIVE',on=!b.off_until,name=real?'Real money':'Paper money';
  const [pct,setPct]=useState(b.max_pct);
  const [target,setTarget]=useState(b.target_r);
  const [asking,setAsking]=useState(false);
  const [busy,setBusy]=useState(false);
  const [result,setResult]=useState(null);
  useEffect(()=>setPct(b.max_pct),[b.max_pct]);
  useEffect(()=>setTarget(b.target_r),[b.target_r]);
  async function send(path,method,body,done){
    setBusy(true);setResult(null);
    try{await call('/api/stocks'+path,method,body);setResult({ok:true,text:done});setAsking(false);await refresh();}
    catch(e){setResult({ok:false,text:e.message})}finally{setBusy(false)}
  }
  // Only what you edited, so an old page can't undo a change made somewhere else.
  const changed={...(Number(pct)!==b.max_pct&&{max_stop_loss_pct:number(pct)}),...(Number(target)!==b.target_r&&{target_r:number(target)})};
  const save=()=>send(real?'/live/settings':'/settings','PATCH',changed,`${name}: saved. The maximum stop-loss is ${Number(pct)}%. The target applies to new trades.`);
  const turnOn=()=>send(`/stops?book=${b.book}`,'POST',{on:true},`${name}: stop-losses are on.`);
  const turnOff=()=>send(real?'/live/stops-off':'/stops?book=PAPER','POST',{on:false},`${name}: stop-losses are off until 8 AM India time.`);
  const valid=Number(pct)>=1&&Number(pct)<=50&&target!==''&&(Number(target)===0||Number(target)>=1)&&Number(target)<=20;
  return <div className="money-row">
    <div className="control-row">
      <div><b>{name}</b> <span className={'pill '+(on?'green':'red')}>{on?'Stop-loss on':'Stop-loss OFF'}</span>
        {!on&&<p className="red small">No trade is closed at its stop. It turns back on by itself {when(b.off_until)} your time.</p>}</div>
      <div className="actions">
        <label className="small">Maximum stop-loss (%) <input type="number" min="1" max="50" step="1" value={pct} onChange={e=>setPct(e.target.value)} aria-label={`${name} maximum stop-loss (%)`}/></label>
        <label className="small">Target, times the planned loss (0 = none, or 1 to 20) <input type="number" min="0" max="20" step="0.5" value={target} onChange={e=>setTarget(e.target.value)} aria-label={`${name} target, times the planned loss`}/></label>
        <button disabled={busy||!valid||Object.keys(changed).length===0} onClick={save}>Save</button>
        {on?<button className="secondary" disabled={busy||asking} onClick={()=>setAsking(true)}>Turn off for this session</button>
          :<button disabled={busy} onClick={turnOn}>Turn on</button>}
      </div>
    </div>
    {on&&valid&&Number(pct)<b.max_pct&&<p className="small">A trade that is already {Number(pct)}% or more below its highest price is then sold at the next live price.</p>}
    <Result result={result}/>
    {asking&&on&&<div><p className="small">Without a stop-loss, a trade can lose far more than planned{real?', and this is REAL money. The stops and targets held at Upstox are cancelled too':''}. Stops come back on at 8 AM India time, and any trade already past its stop is then sold. Daily loss limits still block new trades.</p>
      <button className="danger" disabled={busy} onClick={turnOff}>Turn off stop-losses</button>{' '}
      <button className="secondary" onClick={()=>setAsking(false)}>Keep them on</button></div>}
  </div>;
}
