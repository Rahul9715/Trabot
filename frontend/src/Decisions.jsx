import React,{useCallback,useEffect,useState} from 'react';

const pct=(x,d=1)=>x==null?'–':`${x>0?'+':x<0?'−':''}${Math.abs(x*100).toFixed(d)}%`;
const day=d=>new Date(d+'T12:00').toLocaleDateString([],{day:'numeric',month:'short'});
const tone=x=>x==null||Math.abs(x)<0.0005?'':x<0?'red':'green-text';
const plural=(n,one,many=one+'s')=>`${n.toLocaleString()} ${n===1?one:many}`;
const KINDS=[['taken','Traded'],['skipped','Skipped'],['waiting','Waiting']];
const EMPTY={taken:0,skipped:0,waiting:0};

function outcome(r){
  if(r.status==='DONE') return <><b className={tone(r.share)}>{pct(r.share)}</b><div className="muted small">{r.leave}, {day(r.closed)}</div></>;
  if(r.status==='OPEN') return <><span className={tone(r.share)}>{pct(r.share)} so far</span><div className="muted small">Still being followed</div></>;
  if(r.status==='MISSED') return <span className="muted">{r.leave||'No entry: it opened above the price limit'}</span>;
  if(r.status==='WAITING') return <span className="muted">Not started yet</span>;
  return <span className="muted">Not worked out</span>;
}

export function DecisionsTab({call}){
  const [d,setD]=useState(null),[err,setErr]=useState('');
  const [source,setSource]=useState('STOCKS_IN'),[days,setDays]=useState(30),[reason,setReason]=useState('');
  const load=useCallback(async()=>{
    try{const x=await call(`/api/decisions?source=${source}&days=${days}`);setD(x);setErr('');}catch(e){setErr(e.message);}
  },[source,days]);
  useEffect(()=>{load();const t=setInterval(load,30000);return()=>clearInterval(t)},[load]);
  if(!d) return <section className="panel">{err?<div className="error">{err}</div>:<p className="muted">Loading the decisions…</p>}</section>;

  const total=k=>d.days.reduce((n,x)=>n+x[k],0);
  const skips=d.reasons.filter(r=>!['TAKEN','WAITING'].includes(r.code));
  const followed=skips.reduce((n,r)=>n+r.followed,0),won=skips.reduce((n,r)=>n+r.won,0);
  const average=followed?skips.reduce((n,r)=>n+(r.average||0)*r.followed,0)/followed:null;
  const rows=d.rows.filter(r=>!reason||r.reason===reason);
  return <div className="decisions">
    {err&&<div className="error" role="alert">{err}</div>}
    <div className="filter-row">
      <select aria-label="Which trades" value={source} onChange={e=>{setSource(e.target.value);setReason('')}}>{d.sources.map(s=><option key={s.id} value={s.id}>{s.label}</option>)}</select>
      <select aria-label="Period" value={days} onChange={e=>setDays(Number(e.target.value))}>{[[7,'Last 7 days'],[30,'Last 30 days'],[90,'Last 90 days'],[365,'Last year']].map(([v,l])=><option key={v} value={v}>{l}</option>)}</select>
    </div>

    <div className="stats">
      <div className="metric"><span>Potential trades found</span><strong>{d.total.toLocaleString()}</strong></div>
      <div className="metric"><span>Traded</span><strong>{total('taken').toLocaleString()}</strong></div>
      <div className="metric"><span>Skipped</span><strong>{total('skipped').toLocaleString()}</strong></div>
      <div className="metric"><span>Average result of skipped trades</span><strong className={tone(average)}>{pct(average)}</strong>
        <p className="muted small">{followed?`${won} of ${followed.toLocaleString()} would be in profit, open ones included`:'None has started yet'}</p></div>
    </div>

    <section className="panel">
      <div className="panel-title"><span>Found, traded and skipped for each session</span></div>
      {d.days.length?<DayChart days={d.days}/>:<p className="muted">Nothing yet. Trabot logs potential trades after each market close.</p>}
    </section>

    {skips.length>0&&<section className="panel">
      <div className="panel-title"><span>Why trades were skipped, and how they turned out</span></div>
      <Reasons rows={d.reasons}/>
      <p className="muted small">{/^OPTION/.test(source)?`Options that weren't bought are followed on live prices, as if they had been, without your limits. That needs Trabot running and usable prices at the time${source==='OPTIONS'?', and of the setups that are only listed the best 10 a day are followed':''}. Results are after costs, as a share of the money paid. Older ones can't be worked out, because past option prices have no buying and selling price.`
        :'Every potential trade is followed to its end, whether or not Trabot took it. Results are after costs, as a share of the money in the trade. Open trades count at their latest price. They are pretend results: a real trade can end differently.'}</p>
    </section>}

    {d.lessons&&<Lessons x={d.lessons}/>}

    <section className="panel">
      <div className="panel-title"><span>Latest decisions</span></div>
      {d.reasons.length>1&&<div className="filter-row"><select aria-label="Reason" value={reason} onChange={e=>setReason(e.target.value)}>
        <option value="">Every decision</option>{d.reasons.map(r=><option key={r.code} value={r.code}>{r.label} ({r.found})</option>)}</select></div>}
      {rows.length===0?<p className="muted">None in this period.</p>:
      <div className="table-wrap"><table><thead><tr><th>Session</th><th>Stock</th><th>Decision</th><th>If it had been traded</th></tr></thead>
        <tbody>{rows.map(r=><tr key={r.id}><td>{day(r.session_day)}</td><td title={r.why}><b>{r.symbol}</b><div className="muted small">{r.rule}</div></td>
          <td>{r.reason_label}{r.note&&<div className="muted small">{r.note}</div>}{r.actual!=null&&<div className="small">Your trade closed at <b className={tone(r.actual)}>{pct(r.actual)}</b></div>}</td>
          <td>{outcome(r)}</td></tr>)}</tbody></table></div>}
      {d.total>d.rows.length&&<p className="muted small">Showing the latest {d.rows.length} of {d.total.toLocaleString()}.</p>}
    </section>
  </div>;
}

function DayChart({days}){
  const [at,setAt]=useState(null);
  const W=window.innerWidth<600?360:1000,H=210,L=34,B=24,T=10;
  const most=Math.max(1,...days.map(x=>x.taken+x.skipped+x.waiting));
  const unit=[1,2,5,10,20,25,50,100,200,250,500,1000,2000].find(u=>most/u<=4)||5000,top=Math.ceil(most/unit)*unit;
  const slot=(W-L)/days.length,bar=Math.min(24,slot*0.7),y=v=>T+(H-T-B)*(1-v/top);
  const every=Math.ceil(days.length/(W<600?4:10)),shown=at==null?null:days[at];
  return <div className="day-chart">
    <div className="chart-legend">{KINDS.map(([k,l])=><span key={k}><i className={'key '+k}/>{l}</span>)}</div>
    <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Potential trades found for each session, split into traded, skipped and waiting. The table below has every trade." onMouseLeave={()=>setAt(null)}>
      {Array.from({length:Math.round(top/unit)+1},(_,i)=>i*unit).map(v=><g key={v}><line className="grid-line" x1={L} x2={W} y1={y(v)} y2={y(v)}/><text x={L-6} y={y(v)+4} textAnchor="end">{v}</text></g>)}
      {days.map((x,i)=>{let sum=0;const left=L+slot*i+(slot-bar)/2,full=x.taken+x.skipped+x.waiting;return <g key={x.day}>
        {KINDS.filter(([k])=>x[k]).map(([k])=>{const from=y(sum);sum+=x[k];const to=y(sum),last=sum===full,h=Math.max(1,from-to-(last?0:2)),r=last?Math.min(4,h,bar/2):0;
          return <path key={k} className={'seg '+k} d={`M${left},${to+h+(last?0:2)}V${from-h+r}q0,${-r} ${r},${-r}h${bar-2*r}q${r},0 ${r},${r}V${to+h+(last?0:2)}z`}/>})}
        {i%every===0&&<text x={left+bar/2} y={H-6} textAnchor="middle">{day(x.day)}</text>}
        <rect className={'hit'+(at===i?' on':'')} x={L+slot*i} y={T} width={slot} height={H-T-B} tabIndex="0" aria-label={`${day(x.day)}: ${x.taken} traded, ${x.skipped} skipped, ${x.waiting} waiting`}
          onMouseEnter={()=>setAt(i)} onFocus={()=>setAt(i)} onBlur={()=>setAt(null)}/></g>})}
    </svg>
    <p className="small chart-note" aria-live="polite">{shown?<><b>{day(shown.day)}</b>: {plural(shown.taken+shown.skipped+shown.waiting,'potential trade')}, {shown.taken} traded, {shown.skipped} skipped{shown.waiting?`, ${shown.waiting} waiting`:''}</>
      :<span className="muted">Point at a bar for its numbers.</span>}</p>
  </div>;
}

function Reasons({rows}){
  const most=Math.max(...rows.map(r=>r.found)),widest=Math.max(0.01,...rows.map(r=>Math.abs(r.average||0)));
  return <div className="table-wrap"><table className="reasons"><thead><tr><th>Reason</th><th>Trades</th><th>Average result if traded</th><th>What it says so far</th></tr></thead>
    <tbody>{rows.filter(r=>r.code!=='WAITING').map(r=><tr key={r.code}>
      <td>{r.code==='TAKEN'?<b>Traded, for comparison</b>:r.label}</td>
      <td><div className="count-bar"><i className={r.code==='TAKEN'?'taken':'skipped'} style={{width:`${70*r.found/most}%`}}/><span>{r.found}</span></div></td>
      <td>{r.average==null?<span className="muted">–</span>:<div className="result-bar" title={`${plural(r.followed,'trade')}, ${r.won} in profit`}>
        <div className="half left">{r.average<0&&<i style={{width:`${100*-r.average/widest}%`}}/>}</div><div className="half right">{r.average>=0&&<i style={{width:`${100*r.average/widest}%`}}/>}</div>
        <span>{pct(r.average)}</span></div>}</td>
      <td className="small">{r.followed===0?<span className="muted">None has started yet</span>
        :<>{r.won} of {r.followed} in profit{r.open?`, ${r.open} still open`:''}.{' '}{!r.enough?<span className="muted">Too few to judge.</span>
          :r.code==='TAKEN'?'':r.average<0?'Skipping them has avoided losses so far.':'Skipping them has missed gains so far.'}</>}</td>
    </tr>)}</tbody></table></div>;
}

const per100=x=>`${x<0?'lost':'made'} ${Math.abs(x*100).toFixed(0)}`;
const compare=x=>`For every 100 put at risk, these ${plural(x.trades,'trade')} ${per100(x.average)} on average${x.other_average==null?'':`, and the strategy's others ${per100(x.other_average)}`}`;
const STEP={NOTICED:'Noticed',USED:'Now in use',OPEN:'Dropped'};
function Lessons({x}){
  return <section className="panel">
    <div className="panel-title"><span>What Trabot has learned</span></div>
    {x.used.length?<ul>{x.used.map(l=><li key={l.lesson}><b>{l.lesson}</b><div className="muted small">{compare(l)}. In use{l.since<=x.past_prices_to?', learned from past prices':` since ${day(l.since)}`}.</div></li>)}</ul>
      :<p className="muted">Nothing is in use yet.</p>}
    {x.noticed.length>0&&<details className="sources"><summary>Noticed, and being checked on new trades ({x.noticed.length})</summary><ul>{x.noticed.map(l=><li key={l.lesson}>{l.lesson}<div className="muted small">{compare(l)}.</div></li>)}</ul></details>}
    {x.changes.length>0&&<details className="sources" open><summary>Changes it made ({x.changes.length})</summary><ul>{x.changes.map((c,i)=><li key={i}>{day(c.day)}. {STEP[c.to]}: {c.lesson}<div className="muted small">{compare(c)}.</div></li>)}</ul></details>}
    <p className="muted small">After every close, Trabot tests {x.checked} possible changes on all potential trades, taken or skipped. A change must pass once to be noticed, then again on new trades only: at least {x.enough} of each kind, from at least {x.weeks} weeks. It is dropped if later trades stop agreeing.
      It can't change your limits, stops or the switch to real money. With real money it can only use changes that skip trades.</p>
  </section>;
}
