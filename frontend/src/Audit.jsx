import React,{useCallback,useEffect,useState} from 'react';
import {Activity,Filter,RefreshCw} from 'lucide-react';

export function AuditTab({call,setError,setNotice}){
  const [events,setEvents]=useState([]);
  const [text,setText]=useState('');
  const [type,setType]=useState('');
  const [day,setDay]=useState('');
  const load=useCallback(async()=>{try{setEvents(await call('/api/audit/events?limit=100'))}catch(e){setError(e.message)}},[call,setError]);
  useEffect(()=>{load();const t=setInterval(load,5000);return()=>clearInterval(t)},[load]);
  async function verify(){
    try{const v=await call('/api/audit/verify');setNotice(v.valid?`Chain verified: ${v.verified_events} events OK.`:`Chain broken at seq ${v.failed_seq}.`);}catch(e){setError(e.message)}
  }
  const has=s=>s?.toLowerCase().includes(text.toLowerCase());
  const shown=events.filter(e=>(!text||has(e.event_type)||has(e.entity_id)||has(e.actor))&&(!type||e.event_type===type)&&(!day||e.occurred_at?.startsWith(day)));
  return <section className="panel">
    <div className="panel-title"><Activity/> Immutable audit ledger
      <div className="actions"><button onClick={load}><RefreshCw size={14}/> Refresh</button><button className="secondary" onClick={verify}>Verify chain</button></div>
    </div>
    <div className="filter-row">
      <Filter size={14} className="filter-icon"/>
      <input type="text" placeholder="Text, entity or actor…" value={text} onChange={e=>setText(e.target.value)}/>
      <select aria-label="Event type" value={type} onChange={e=>setType(e.target.value)}>
        <option value="">All event types</option>{[...new Set(events.map(e=>e.event_type))].sort().map(t=><option key={t}>{t}</option>)}
      </select>
      <input aria-label="Date" type="date" value={day} onChange={e=>setDay(e.target.value)}/>
      <button className="secondary" onClick={()=>{setText('');setType('');setDay('')}}>Clear</button>
    </div>
    <p className="muted small">Append-only SQLite + SHA-256 hash chain. Showing {shown.length} of the latest {events.length} events.</p>
    <div className="table-wrap"><table><thead><tr><th>Seq</th><th>Time (UTC)</th><th>Event</th><th>Actor</th><th>Entity</th><th>Hash</th></tr></thead>
    <tbody>{shown.length?shown.map(e=><tr key={e.event_id}>
      <td>{e.seq}</td><td>{e.occurred_at?.slice(0,19).replace('T',' ')}</td><td>{e.event_type}</td><td>{e.actor||'—'}</td><td>{e.entity_id||'—'}</td><td>{e.event_hash?.slice(0,14)}…</td>
    </tr>):<tr><td colSpan="6">No events match filters.</td></tr>}</tbody></table></div>
  </section>;
}
