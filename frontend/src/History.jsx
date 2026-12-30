import React,{useEffect,useState} from 'react';
import {money,signed,tone,when} from './format.js';

const PAGE=10;
const COLUMNS=['desk','symbol','trade','entry','exit','price_currency','result','result_currency','reason','opened_at','closed_at'];
// A cell that starts with one of these could run as a formula in a spreadsheet.
const cell=v=>{const s=typeof v==='number'?String(v):String(v??'').replace(/^[=+\-@\t]/,"'$&");return /[",\n]/.test(s)?`"${s.replaceAll('"','""')}"`:s};

// Every closed trade since the start. `closed` changes when a trade closes, so the list is read again.
export function History({call,live,closed,why}){
  const [book,setBook]=useState('PAPER');
  const [size,setSize]=useState(PAGE);
  const [d,setD]=useState(null);
  const [err,setErr]=useState('');
  useEffect(()=>{
    let gone=false;
    const load=()=>call(`/api/history?book=${book}&limit=${size}`).then(x=>{if(!gone){setD(x);setErr('')}},e=>{if(!gone) setErr(e.message)});
    load();const t=setInterval(load,30000);
    return()=>{gone=true;clearInterval(t)};
  },[call,book,size,closed]);
  async function download(){
    try{
      const all=await call(`/api/history?book=${book}&limit=100000`);
      const csv=[COLUMNS,...all.trades.map(t=>COLUMNS.map(c=>t[c]))].map(r=>r.map(cell).join(',')).join('\n');
      const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(['\ufeff'+csv],{type:'text/csv'}));
      a.download=`trabot-${book==='LIVE'?'real':'paper'}-trades.csv`;a.click();URL.revokeObjectURL(a.href);setErr('');
    }catch(e){setErr(e.message)}
  }
  const shown=d?.book===book?d:null;
  return <section className="panel" id="past">
    <div className="panel-title"><span>Past trades{shown?` (${shown.total}${shown.total?`, ${shown.won} in profit`:''})`:''}</span>
      <div className="actions">
        {live&&<button className="secondary" onClick={()=>{setBook(book==='LIVE'?'PAPER':'LIVE');setSize(PAGE)}}>{book==='LIVE'?'Show paper trades':'Show real trades'}</button>}
        {shown?.total>0&&<button className="secondary" onClick={download}>Download all</button>}
      </div></div>
    <p className="muted small">{book==='LIVE'?'Real money.':'Paper money.'} Every finished trade is kept, also after restarts and updates.</p>
    {err&&<div className="error" role="alert">The past trades couldn't be loaded: {err}</div>}
    {shown&&shown.total===0&&<div className="muted"><p>No {book==='LIVE'?'real':'paper'} trade has finished yet.</p>{why}</div>}
    {shown?.total>0&&<div className="table-wrap"><table><thead><tr><th>Name</th><th>Trade</th><th>Entry</th><th>Exit</th><th>Result after costs</th><th>Why it closed</th><th>Closed</th></tr></thead>
      <tbody>{shown.trades.map(t=><tr key={t.id}><td><b>{t.symbol}</b><div className="muted small">{t.desk}</div></td><td>{t.trade}</td>
        <td>{money(t.entry,t.price_currency)}</td><td>{money(t.exit,t.price_currency)}</td>
        <td className={tone(t.result)}>{signed(t.result,t.result_currency)}</td><td>{t.reason}</td><td>{t.closed_at?when(t.closed_at):`Opened ${when(t.opened_at)}`}</td></tr>)}</tbody></table></div>}
    {shown&&shown.total>shown.trades.length&&<button className="secondary" onClick={()=>setSize(size+50)}>Show more</button>}
  </section>;
}
