import React,{useCallback,useEffect,useState} from 'react';
import {NumberField,SaveBar,useEdits} from './SettingsForm.jsx';

const money=(n,cur)=>n==null?'—':(cur==='USD'?'$':'₹')+Math.abs(Number(n)).toLocaleString(cur==='USD'?'en-US':'en-IN',{minimumFractionDigits:2,maximumFractionDigits:2});
const rupees=n=>n==null?'—':(n<0?'−₹':'+₹')+Math.abs(Math.round(n)).toLocaleString('en-IN');
const tone=n=>n==null||Math.abs(n)<0.5?'':n<0?'red':'green-text';
const when=t=>t?new Date(t).toLocaleString([],{day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'}):'—';
const cur=m=>m==='US'?'USD':'INR';
const STATUS={WAITING:'Waiting',LISTED:'Listed only',TRADED:'Traded',SKIPPED:'Skipped',EXPIRED:'Not traded'};
const RULE={PULLBACK:'Dip in an uptrend',BREAKOUT:'20-day high',MOMENTUM:'Twelve-month momentum',OPENING_RANGE:'Opening range',TREND_SPREAD:'Spread with the trend'};
// Results on past prices, after costs. docs/SCANNER.md has the full tables.
const EVIDENCE={
  INTRADAY:'About break-even in a small test (119 trades, 2023 to 2024). No proven edge.',
  SWING:'Lost money on unseen prices from 2022 to 2026.',
  SWING_US:'Lost money on unseen prices from 2018 to 2026.',
  MONTHLY:'With the fixed stop and target it uses now, it made 26% from Nov 2022 to Dec 2026, while a Nifty 50 fund made 46%. No proven edge. Its stop stays 20% below the purchase price, because a trailing stop did worse.',
  OPTIONS:'About break-even on Nifty from 2022 to 2026, with large swings. Not tested on stock options.',
};
const FIELDS=[['risk_per_trade','Most you plan to lose on one trade (₹, before costs)',100],['max_positions','Max open trades',1],['max_entries_per_day','Max new trades per day',1]];

function what(t){
  if(!t.legs) return `${t.direction>0?'Bought':'Sold short'} ${t.qty}`;
  const [a,b]=JSON.parse(t.legs);
  return `Bought ${a.strike} ${a.kind}, sold ${b.strike} ${b.kind}, ${t.qty} units, expiry ${t.expiry}`;
}

// What the buttons and the limits form do. Shared by the Scanner tab and the Dashboard.
export function useScannerActions(call,load){
  const [busy,setBusy]=useState(false);
  const [err,setErr]=useState('');
  const [note,setNote]=useState('');
  async function act(path,body,done,method='POST'){
    setBusy(true);setErr('');setNote('');
    try{await call('/api/scanner'+path,method,body??{});setNote(done);await load();}
    catch(e){setErr(e.message);}finally{setBusy(false)}
  }
  const sendSettings=async changes=>{await call('/api/scanner/settings','PATCH',changes);await load()};
  return {busy,err,note,act,sendSettings};
}

export function ScannerControls({d,act,busy,children}){
  const stopped=d.halted||d.styles.some(s=>s.stopped);
  return <section className="panel">
      <div className="control-row">
        <div>
          <b>Scanner is {d.halted?'halted':d.on?'on':'off'}</b> <span className="pill green">Paper money only</span>
          <p className="muted">{d.halted?d.halted+'. Open trades are still protected by their stops.'
            :d.on?'It enters and exits paper trades by itself, within the limits below.'
            :'The scanner still lists setups. No new trades are opened.'}</p>
        </div>
        <div className="actions">
          {stopped&&<button disabled={busy} onClick={()=>act('/halt/clear',{},'Cleared.')}>{d.halted?'Clear halt':'Restart stopped styles'}</button>}
          {!d.halted&&<button className={d.on?'secondary':''} disabled={busy} onClick={()=>act('/switch',{on:!d.on},d.on?'Paper trading is off.':'Paper trading is on.')}>{d.on?'Turn off':'Turn on'}</button>}
          {!d.halted&&<button className="danger" disabled={busy} onClick={()=>act('/halt',{},'Halted. No new trades will be opened.')}>Halt now</button>}
        </div>
      </div>
      {children}
  </section>;
}

export function ScannerTab({call}){
  const [d,setD]=useState(null);
  const [lost,setLost]=useState(''); // a failed refresh, which the next good one clears
  const [pick,setPick]=useState('MONTHLY');
  const load=useCallback(async()=>{
    try{setD(await call('/api/scanner/overview'));setLost('');}catch(e){setLost(e.message);}
  },[]);
  useEffect(()=>{load();const t=setInterval(load,5000);return()=>clearInterval(t)},[load]);
  const {busy,err,note,act,sendSettings}=useScannerActions(call,load);
  if(!d) return <section className="panel">{lost?<div className="error">{lost}</div>:<p className="muted">Loading the scanner…</p>}</section>;

  const label=Object.fromEntries(d.styles.map(s=>[s.id,s.label]));
  const chosen=d.styles.find(s=>s.id===pick);
  return <>
    {lost&&<div className="error" role="alert">This page couldn't be refreshed: {lost}</div>}
    {err&&<div className="error" role="alert">{err}</div>}
    {note&&<div className="notice" role="status">{note}</div>}

    <ScannerControls d={d} act={act} busy={busy}>
      {d.markets.map(m=><p key={m.code} className="muted small"><b>{m.code==='IN'?'India':'US'}</b> ({m.is_open?'open':'closed'}): {m.scan
        ?`${m.scan.day}: ${m.scan.checked} of ${m.scan.total} instruments read${m.scan.finished_at?'':' so far'}. The ${m.scan.liquid} most traded of ${m.scan.listed} listed stocks${m.scan.underlyings?`, and all ${m.scan.underlyings} option underlyings`:''}.`
        :'No scan yet. It runs 30 minutes after the market closes.'}</p>)}
      {d.range?.note&&<p className="muted small">Intraday, {d.range.day}: {d.range.note}.</p>}
      {d.alerts.length>0&&<ul className="stock-alerts">{d.alerts.map(a=><li key={a.market+a.code} className={a.level==='ERROR'?'bad':''}>
        <b>{a.market==='IN'?'India':'US'}</b> {a.message}</li>)}</ul>}
    </ScannerControls>

    <div className="scan-styles">{d.styles.map(s=><section className="panel" key={s.id}>
      <div className="panel-title"><span>{s.label}</span></div>
      <div className="kv"><span>Result after costs</span><b className={tone(s.pnl)}>{rupees(s.pnl)}</b></div>
      <div className="kv"><span>Since last close</span><b className={tone(s.day_pnl)}>{rupees(s.day_pnl)}</b></div>
      <div className="kv"><span>Closed trades</span><b>{s.closed?`${s.closed} (${s.won} won)`:0}</b></div>
      <div className="kv"><span>Trading</span><b>{s.stopped?'Stopped':s.locked_today?'Locked today':d.settings[s.id].trade?'Allowed':'List only'}</b></div>
      <p className="muted scan-evidence">{EVIDENCE[s.id]}</p>
    </section>)}</div>

    <section className="panel">
      <div className="panel-title"><span>Open trades ({d.open.length})</span></div>
      {d.open.length===0?<p className="muted">No open trades.</p>:
      <div className="table-wrap"><table><thead><tr><th>Name</th><th>Trade</th><th>Entry</th><th>Last</th><th>Stop</th><th>Target</th><th>Planned max loss</th><th>Result if closed now</th><th></th></tr></thead>
      <tbody>{d.open.map(t=>{const c=cur(t.market);return <tr key={t.id}>
        <td><b>{t.symbol}</b><div className="muted small">{label[t.style]}</div></td><td>{what(t)}</td>
        <td>{money(t.entry,c)}</td><td>{money(t.mark,c)}<div className="muted small">{when(t.mark_at)}</div></td><td>{money(t.stop,c)}</td><td>{money(t.target,c)}</td>
        <td>{money(t.max_loss)}</td><td className={tone(t.pnl)}>{rupees(t.pnl)}</td>
        <td>{t.frozen?<SplitForm t={t} act={act} busy={busy}/>:t.exit_reason?<span className="muted small">Closing at the next live price: {t.exit_reason}</span>
          :<button className="secondary" disabled={busy} onClick={()=>act(`/trades/${t.id}/close`,{},`${t.symbol} will be closed at the next live price.`)}>Close</button>}</td>
      </tr>})}</tbody></table></div>}
    </section>

    <section className="panel">
      <div className="panel-title"><span>Setups{chosen.setups_day?` for ${chosen.setups_day}`:''}</span></div>
      <div className="scan-pick" role="group" aria-label="Trading style">{d.styles.map(s=><button key={s.id} className={s.id===pick?'':'secondary'} aria-pressed={s.id===pick} onClick={()=>setPick(s.id)}>{s.label} ({s.setups_total})</button>)}</div>
      {chosen.setups.length===0?<p className="muted">{pick==='MONTHLY'?'None yet. This list is made on the last session of each month.':'None.'}</p>:
      <div className="table-wrap"><table><thead><tr><th>Name</th><th>Rule</th><th>Why</th><th>Direction</th><th>{pick==='INTRADAY'?'Trigger':pick==='OPTIONS'?'Price':'Pay up to'}</th><th>Status</th></tr></thead>
      <tbody>{chosen.setups.map(x=><tr key={x.id}><td><b>{x.symbol}</b></td><td>{RULE[x.rule]||x.rule}</td><td className="why">{x.why}</td><td>{x.direction>0?'Up':'Down'}</td>
        <td>{money(x.price,cur(x.market))}</td><td>{STATUS[x.status]}{x.note&&<div className="muted small">{x.note}</div>}</td></tr>)}</tbody></table></div>}
      {chosen.setups_total>chosen.setups.length&&<p className="muted small">Showing the first {chosen.setups.length} of {chosen.setups_total}.</p>}
    </section>

    <section className="panel">
      <div className="panel-title"><span>Closed trades</span></div>
      {d.closed.length===0?<p className="muted">No closed trades yet.</p>:
      <div className="table-wrap"><table><thead><tr><th>Name</th><th>Trade</th><th>Entry</th><th>Exit</th><th>Result after costs</th><th>Why it closed</th><th>Closed</th></tr></thead>
      <tbody>{d.closed.map(t=>{const c=cur(t.market);return <tr key={t.id}><td><b>{t.symbol}</b><div className="muted small">{label[t.style]}</div></td><td>{what(t)}</td>
        <td>{money(t.entry,c)}</td><td>{money(t.exit,c)}</td><td className={tone(t.pnl)}>{rupees(t.pnl)}</td><td>{t.exit_reason}</td><td>{when(t.closed_at)}</td></tr>})}</tbody></table></div>}
    </section>

    <ScannerLimits d={d} busy={busy} send={sendSettings}/>
    <section className="panel"><div className="panel-title"><span>Not available to you</span></div><ul className="small">{d.not_offered.map(x=><li key={x}>{x}</li>)}</ul></section>
  </>;
}

function SplitForm({t,act,busy}){
  const [ratio,setRatio]=useState('');
  return <div className="split-form"><p className="small red">{t.frozen}</p>
    <label className="small">New shares for each old share (1 = no split) <input type="number" min="0.01" step="any" value={ratio} onChange={e=>setRatio(e.target.value)}/></label>
    <button disabled={busy||!(Number(ratio)>0)} onClick={()=>act(`/trades/${t.id}/split`,{ratio:Number(ratio)},`${t.symbol} is active again.`)}>Confirm</button></div>;
}

export function ScannerLimits({d,send,busy}){
  const form=useEdits(d.settings);
  const capital=Number(form.get(null,'capital')),fall=Number(form.get(null,'max_drawdown'));
  const problem=(style,k)=>{
    const v=Number(form.get(style,k)),share=k==='risk_per_trade'?d.max_risk_share[style]:k==='max_drawdown'?0.3:null;
    if(share&&v>share*capital) return `Too high for this capital. Enter ₹${Math.floor(share*capital).toLocaleString('en-IN')} or less (${share*100}%).`;
    return k==='daily_loss_limit'&&v>fall?'This can’t be more than the fall that stops a style.':null;
  };
  const field=(style,k,label,step,help)=><NumberField key={k} problem={problem(style,k)} label={label} step={step} value={form.get(style,k)} onChange={v=>form.set(style,k,v)} help={help}/>;
  return <section className="panel">
    <div className="panel-title"><span>Scanner limits</span></div>
    <p className="muted">Each style has its own paper account, so you can compare them fairly.</p>
    <div className="config-grid">
      {field(null,'capital','Paper capital for each style (₹)',1000)}
      {field(null,'daily_loss_limit','Stop a style for the day after losing (₹)',500)}
      {field(null,'max_drawdown','Stop a style after falling this far from its best (₹). Monthly picks stop at 45% instead',500)}
    </div>
    <div className="scan-styles">{d.styles.map(({id,label})=>{
      const over=Number(form.get(id,'risk_per_trade'))>Number(form.get(null,'daily_loss_limit'));
      const help=[id==='OPTIONS'?'For an option spread this is the whole price paid, because all of it can be lost.':'The loss if the stop is hit, not the money used in the trade.',id==='OPTIONS'&&'One Nifty spread can lose about ₹5,000, so a smaller amount finds few or no trades.',over&&'One full loss passes the daily limit, so this style then stops for the day.'].filter(Boolean).join(' ');
      return <fieldset key={id} className="stock-fieldset"><legend>{label}</legend>
      <label className="toggle-row"><input type="checkbox" checked={form.get(id,'trade')} onChange={e=>form.set(id,'trade',e.target.checked)}/> <span>Paper trade these setups</span></label>
      {FIELDS.map(([k,name,step])=>field(id,k,name,step,k==='risk_per_trade'?help:null))}
    </fieldset>})}</div>
    <SaveBar form={form} busy={busy} send={send} done="Limits saved."/>
  </section>;
}
