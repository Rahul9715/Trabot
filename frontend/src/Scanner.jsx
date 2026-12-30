import React,{useCallback,useEffect,useState} from 'react';
import {NumberField,SaveBar,useEdits} from './SettingsForm.jsx';
import {optionLegs} from './format.js';

const money=(n,cur)=>n==null?'—':(cur==='USD'?'$':'₹')+Math.abs(Number(n)).toLocaleString(cur==='USD'?'en-US':'en-IN',{minimumFractionDigits:2,maximumFractionDigits:2});
const rupees=n=>n==null?'—':(n<0?'−₹':'+₹')+Math.abs(Math.round(n)).toLocaleString('en-IN');
const tone=n=>n==null||Math.abs(n)<0.5?'':n<0?'red':'green-text';
const when=t=>t?new Date(t).toLocaleString([],{day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'}):'—';
const cur=m=>m==='US'?'USD':'INR';
const STATUS={WAITING:'Waiting',LISTED:'Listed only',TRADED:'Traded',SKIPPED:'Skipped',EXPIRED:'Not traded'};
const RULE={PULLBACK:'Dip in an uptrend',BREAKOUT:'20-day high',MOMENTUM:'Twelve-month momentum',OPENING_RANGE:'Opening range',TREND_SPREAD:'Spread with the trend',WALL_BREAK:'Through a level option sellers defend'};
// Results on past prices, after costs. docs/SCANNER.md has the full tables.
const EVIDENCE={
  INTRADAY:'About break-even in a small test (119 trades, 2023 to 2024). No proven edge.',
  SWING:'Lost money on unseen prices from 2022 to 2026.',
  SWING_US:'Lost money on unseen prices from 2018 to 2026.',
  MONTHLY:'With the fixed stop and target it uses now, it made 26% from Nov 2022 to Dec 2026, while a Nifty 50 fund made 46%. No proven edge. Its stop stays 20% below the purchase price, because a trailing stop did worse.',
  OPTIONS:'Lost money on Nifty from 2022 to 2026, about ₹190 a trade. One lot needs about ₹35,000. Not tested on stock options.',
  OPTION_DAY:'Lost money on past prices: about ₹190 a trade on Nifty from 2022 to 2026, with 30% of trades won. It is here to collect practice results, not because it is expected to earn.',
};
const FIELDS=[['risk_per_trade','Risk per trade (₹, before costs)',100],['max_positions','Max open trades',1],['max_entries_per_day','Max new trades per day',1]];

function what(t){
  if(!t.legs) return `${t.direction>0?'Bought':'Sold short'} ${t.qty}`;
  return `${optionLegs(t)}, ${t.qty} units, expiry ${t.expiry}`;
}

export function ScannerTab({call}){
  const [d,setD]=useState(null);
  const [err,setErr]=useState('');
  const [lost,setLost]=useState(''); // a failed refresh, which the next good one clears
  const [note,setNote]=useState('');
  const [busy,setBusy]=useState(false);
  const [pick,setPick]=useState('MONTHLY');
  const load=useCallback(async()=>{
    try{setD(await call('/api/scanner/overview'));setLost('');}catch(e){setLost(e.message);}
  },[]);
  useEffect(()=>{load();const t=setInterval(load,5000);return()=>clearInterval(t)},[load]);
  async function act(path,body,done,method='POST'){
    setBusy(true);setErr('');setNote('');
    try{await call('/api/scanner'+path,method,body??{});setNote(done);await load();}
    catch(e){setErr(e.message);}finally{setBusy(false)}
  }
  if(!d) return <section className="panel">{lost?<div className="error">{lost}</div>:<p className="muted">Loading the scanner…</p>}</section>;

  const label=Object.fromEntries(d.styles.map(s=>[s.id,s.label]));
  const stopped=d.halted||d.styles.some(s=>s.stopped);
  const chosen=d.styles.find(s=>s.id===pick);
  return <>
    {lost&&<div className="error" role="alert">This page couldn't be refreshed: {lost}</div>}
    {err&&<div className="error" role="alert">{err}</div>}
    {note&&<div className="notice" role="status">{note}</div>}

    <section className="panel">
      <div className="control-row">
        <div>
          <b>Paper trading is {d.halted?'halted':d.on?'on':'off'}</b> <span className="pill green">Paper money only</span>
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
      {d.markets.map(m=><p key={m.code} className="muted small"><b>{m.code==='IN'?'India':'US'}</b> ({m.is_open?'open':'closed'}): {m.scan
        ?`${m.scan.day}: ${m.scan.checked} of ${m.scan.total} instruments read${m.scan.finished_at?'':' so far'}. The ${m.scan.liquid} most traded of ${m.scan.listed} listed stocks${m.scan.underlyings?`, and all ${m.scan.underlyings} option underlyings`:''}.`
        :'No scan yet. It runs 30 minutes after the market closes.'}</p>)}
      {d.range?.note&&<p className="muted small">Intraday, {d.range.day}: {d.range.note}.</p>}
      {d.walls&&d.settings.OPTION_DAY.trade&&<p className="muted small">Nifty options, {d.walls.day}: {d.walls.note?`${d.walls.note}.`:`most calls are open at ${d.walls.levels.find(x=>x[0]>0)?.[1]??'no strike nearby'}, most puts at ${d.walls.levels.find(x=>x[0]<0)?.[1]??'no strike nearby'}. ${d.walls.broke?'One of them gave way today.':'It buys only if Nifty breaks through one and sellers leave.'}`}</p>}
      {d.alerts.length>0&&<ul className="stock-alerts">{d.alerts.map(a=><li key={a.market+a.code} className={a.level==='ERROR'?'bad':''}>
        <b>{a.market==='IN'?'India':'US'}</b> {a.message}</li>)}</ul>}
    </section>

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
        <td>{money(t.entry,c)}</td><td>{money(t.mark,c)}<div className="muted small">{when(t.mark_at)}</div></td><td>{money(t.stop,c)}{t.level&&<div className="muted small">or {t.symbol} back at {t.level}</div>}</td><td>{t.goal?`${t.symbol} at ${t.goal}`:t.style==='OPTION_DAY'?'None, closes 3:10 PM':money(t.target,c)}</td>
        <td>{money(t.max_loss)}</td><td className={tone(t.pnl)}>{rupees(t.pnl)}</td>
        <td>{t.frozen?<SplitForm t={t} act={act} busy={busy}/>:t.exit_reason?<span className="muted small">Closing at the next live price: {t.exit_reason}</span>
          :<button className="secondary" disabled={busy} onClick={()=>act(`/trades/${t.id}/close`,{},`${t.symbol} will be closed at the next live price.`)}>Close</button>}</td>
      </tr>})}</tbody></table></div>}
    </section>

    <section className="panel">
      <div className="panel-title"><span>Setups{chosen.setups_day?` for ${chosen.setups_day}`:''}</span></div>
      <div className="scan-pick" role="group" aria-label="Trading style">{d.styles.map(s=><button key={s.id} className={s.id===pick?'':'secondary'} aria-pressed={s.id===pick} onClick={()=>setPick(s.id)}>{s.label} ({s.setups_total})</button>)}</div>
      {chosen.setups.length===0?<p className="muted">{pick==='MONTHLY'?'None yet. This list is made on the last session of each month.':'None.'}</p>:
      <div className="table-wrap"><table><thead><tr><th>Name</th><th>Rule</th><th>Why</th><th>Direction</th><th>{pick==='INTRADAY'?'Trigger':pick==='OPTIONS'?'Price':pick==='OPTION_DAY'?'Level':'Pay up to'}</th><th>Status</th></tr></thead>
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

    <section className="panel">
      <div className="panel-title"><span>First paper trades with ₹30,000</span></div>
      <p className="muted">₹20,000 here to buy one Nifty option at a time, at most one a day and never overnight, and ₹10,000 for Indian stocks in the Stocks tab. The other Scanner styles and US stocks stop opening trades. A day stops after losing ₹3,000, and options stop completely after falling ₹6,000 from their best. Open trades stay protected, and this doesn't turn paper trading on.</p>
      <button disabled={busy} onClick={()=>act('/first-trades',{},'The ₹30,000 limits are set in both tabs. Turn on paper trading in each tab to start.')}>Use these limits</button>
    </section>

    <Limits d={d} busy={busy} send={async changes=>{await call('/api/scanner/settings','PATCH',changes);await load()}}/>
    <section className="panel"><div className="panel-title"><span>Not available to you</span></div><ul className="small">{d.not_offered.map(x=><li key={x}>{x}</li>)}</ul></section>
  </>;
}

function SplitForm({t,act,busy}){
  const [ratio,setRatio]=useState('');
  return <div className="split-form"><p className="small red">{t.frozen}</p>
    <label className="small">New shares for each old share (1 = no split) <input type="number" min="0.01" step="any" value={ratio} onChange={e=>setRatio(e.target.value)}/></label>
    <button disabled={busy||!(Number(ratio)>0)} onClick={()=>act(`/trades/${t.id}/split`,{ratio:Number(ratio)},`${t.symbol} is active again.`)}>Confirm</button></div>;
}

function Limits({d,send,busy}){
  const form=useEdits(d.settings);
  const field=(style,k,label,step,help)=><NumberField key={k} label={label} step={step} value={form.get(style,k)} onChange={v=>form.set(style,k,v)} help={help}/>;
  return <section className="panel">
    <div className="panel-title"><span>Limits</span></div>
    <p className="muted">Each style has its own paper account, so you can compare them fairly.</p>
    <div className="config-grid">
      {field(null,'capital','Paper capital for each style (₹)',1000)}
      {field(null,'daily_loss_limit','Stop a style for the day after losing (₹)',500)}
      {field(null,'max_drawdown','Stop a style after falling this far from its best (₹). Monthly picks stop at 45% instead',500)}
    </div>
    <div className="scan-styles">{d.styles.map(({id,label})=>{
      const over=Number(form.get(id,'risk_per_trade'))>Number(form.get(null,'daily_loss_limit'));
      const help=[id==='OPTIONS'&&'One Nifty spread can lose about ₹5,000, so a smaller amount finds few or no trades.',id==='OPTION_DAY'&&'The planned loss of one Nifty lot is usually ₹1,000 to ₹3,500. A fast move can lose more.',over&&'One full loss passes the daily limit, so this style then stops for the day.'].filter(Boolean).join(' ');
      return <fieldset key={id} className="stock-fieldset"><legend>{label}</legend>
      <label className="toggle-row"><input type="checkbox" checked={form.get(id,'trade')} onChange={e=>form.set(id,'trade',e.target.checked)}/> <span>Paper trade these setups</span></label>
      {FIELDS.map(([k,name,step])=>field(id,k,name,step,k==='risk_per_trade'?help:null))}
    </fieldset>})}</div>
    <SaveBar form={form} busy={busy} send={send} done="Limits saved."/>
  </section>;
}
