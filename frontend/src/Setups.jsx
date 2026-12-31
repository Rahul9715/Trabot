import React,{useCallback,useEffect,useState} from 'react';
import {Result} from './SettingsForm.jsx';

const rs=n=>'₹'+Number(n).toLocaleString('en-IN'),yes=v=>v?'On':'Off',plain=v=>String(v);
// [setting, name on the page, how to show it]
const DESK=[['max_drawdown','Fall that gives a warning',rs],['max_cost_to_risk','Costs as a share of the risk, at most',v=>`${Math.round(v*100)}%`],['max_stop_loss_pct','Maximum stop-loss',v=>`${v}%`],['target_r','Target, times the planned loss',plain]];
const MARKET=[['enabled','New trades',yes],['capital','Capital',rs],['risk_per_trade','Most to lose on one trade',rs],['daily_loss_limit','Daily loss limit',rs],['max_positions','Trades open at once',plain],['max_entries_per_day','New trades a day',plain]];
const SCANNER=[['capital','Capital for each style',rs],['daily_loss_limit','Daily loss limit of a style',rs],['max_drawdown','Fall that gives a warning',rs]];
const STYLE=[['trade','New trades',yes],['risk_per_trade','Most to lose on one trade',rs],['max_positions','Trades open at once',plain],['max_entries_per_day','New trades a day',plain]];
const ANALYSER=[['lots','Lots',plain],['max_risk','Largest loss',v=>v==null?'Same as the Scanner':rs(v)],['min_pop','Lowest chance of profit',v=>`${Math.round(v*100)}%`]];

// Every number in a setup that differs from the one in use now.
export function changes(now,setup,styles){
  const out=[],add=(where,a,b,fields)=>{if(a&&b) for(const [k,label,show] of fields) if(b[k]!==undefined&&a[k]!==b[k]) out.push({where,label,from:show(a[k]),to:show(b[k])})};
  add('Stocks',now.stocks,setup.stocks,DESK);
  add('Stocks, India',now.stocks.IN,setup.stocks.IN,MARKET);
  add('Stocks, US',now.stocks.US,setup.stocks.US,MARKET);
  add('Scanner',now.scanner,setup.scanner,SCANNER);
  for(const s of styles) add('Scanner, '+s.label,now.scanner[s.id],setup.scanner[s.id],STYLE);
  add('Options tab',now.analyser,setup.analyser,ANALYSER);
  return out;
}

export function Setups({call,reload,styles,watch}){
  const [d,setD]=useState(null);
  const [ask,setAsk]=useState(null); // {id, kind: 'use' | 'replace' | 'delete'}
  const [name,setName]=useState('');
  const [busy,setBusy]=useState(false);
  const [result,setResult]=useState(null);
  const load=useCallback(()=>call('/api/setups').then(setD).catch(e=>setResult({ok:false,text:e.message})),[call]);
  useEffect(()=>{load()},[load,watch]); // again whenever a limit changes
  async function act(path,method,body,done){
    setBusy(true);setResult(null);
    try{await call('/api/setups'+path,method,body);setAsk(null);setResult({ok:true,text:done});await Promise.all([load(),reload()]);return true;}
    catch(e){setResult({ok:false,text:e.message});}finally{setBusy(false)}
  }
  if(!d) return <section className="panel" id="setups"><p className="muted">Loading your setups…</p><Result result={result}/></section>;
  const all=[d.recommended,...d.saved].map(s=>({...s,diff:changes(d.current,s,styles)}));
  const inUse=all.find(s=>s.diff.length===0),picked=ask&&all.find(s=>s.id===ask.id),full=d.saved.length>=d.most;
  return <section className="panel" id="setups">
    <div className="panel-title"><span>Setups</span><span className="pill">{inUse?`In use: ${inUse.name}`:'In use: your own numbers, not saved'}</span></div>
    <p className="muted small">A setup holds every paper-money limit below. Switching never changes real-money limits, and never turns trading on or off.</p>
    <ul className="setups">{all.map(s=><li key={s.id}>
      <div><b>{s.name}</b><div className="muted small">{s===inUse?'In use now':!s.diff.length?'Same numbers as now':`${s.diff.length} number${s.diff.length===1?'':'s'} differ from now`}</div></div>
      <div className="actions">
        <button disabled={busy||s===inUse} onClick={()=>setAsk({id:s.id,kind:'use'})}>{s.id===d.recommended.id?'Reset to defaults':'Use'}</button>
        {s.id!==d.recommended.id&&<><button className="secondary" disabled={busy||s===inUse} onClick={()=>setAsk({id:s.id,kind:'replace'})}>Replace</button>
          <button className="secondary" disabled={busy} onClick={()=>setAsk({id:s.id,kind:'delete'})}>Delete</button></>}
      </div></li>)}</ul>
    <p className="muted small">{d.recommended.name}: ₹20,000 for one bought Nifty option a day, and ₹10,000 for Indian stocks. The option style lost about ₹190 a trade on past prices, so it is for practice and learning, not expected profit.</p>
    {picked&&<div className="setup-ask" role="group" aria-label="Confirm">
      {ask.kind==='use'?<><b>{picked.name} will change these numbers:</b>
        <div className="table-wrap"><table><thead><tr><th>Where</th><th>Limit</th><th>Now</th><th>New</th></tr></thead>
        <tbody>{picked.diff.map(x=><tr key={x.where+x.label}><td>{x.where}</td><td>{x.label}</td><td>{x.from}</td><td><b>{x.to}</b></td></tr>)}</tbody></table></div>
        <p className="muted small">Open trades stay open. Waiting trades that no longer fit are cancelled.{!inUse&&' Your numbers now are not saved as a setup, so save them first if you want them back.'}</p></>
        :<b>{ask.kind==='replace'?`Replace the numbers saved in ${picked.name} with the ones in use now?`:`Delete ${picked.name}? The limits in use now don't change.`}</b>}
      <div className="actions"><button className={ask.kind==='delete'?'danger':''} disabled={busy} onClick={()=>ask.kind==='use'?act(`/${picked.id}/use`,'POST',{},`${picked.name} is in use.`)
        :ask.kind==='replace'?act('/'+picked.id,'PUT',{name:picked.name},`${picked.name} now holds the numbers in use.`)
        :act('/'+picked.id,'DELETE',undefined,`${picked.name} was deleted.`)}>{ask.kind==='use'?'Use these numbers':ask.kind==='replace'?'Replace':'Delete'}</button>
        <button className="secondary" onClick={()=>setAsk(null)}>Cancel</button></div></div>}
    <Result result={result}/>
    <form className="setup-save" onSubmit={async e=>{e.preventDefault();if(await act('','POST',{name},`Saved as ${name.trim()}.`)) setName('')}}>
      <label>Save the numbers in use now as<input value={name} maxLength="30" placeholder="For example: Careful" disabled={full} onChange={e=>setName(e.target.value)}/></label>
      <button disabled={busy||full||!name.trim()}>Save setup</button>
      <span className="muted small">{full?`All ${d.most} places are used. Replace or delete one.`:`${d.saved.length} of ${d.most} used.`}</span></form>
  </section>;
}
