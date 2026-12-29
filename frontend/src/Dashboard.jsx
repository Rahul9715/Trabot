import React,{useCallback,useEffect,useState} from 'react';
import {Power,RadioTower} from 'lucide-react';
import {StopLossPanel} from './StopLoss.jsx';
import {ResearchPanels} from './Research.jsx';
import {country,currency,money,signed,tone,when} from './format.js';

const WAITING={PROPOSED:'Needs your approval',APPROVED:'Waiting for the market to open',SENT:'Sent to Upstox'};
const FEED={LIVE:'Live',MARKET_CLOSED:'Connected, NSE is closed',WAITING:'Connected, waiting for prices',DISCONNECTED:'Connecting',NO_TOKEN:'Needs an Upstox token'};
const INDEX={'NSE_INDEX|Nifty 50':'Nifty 50','NSE_INDEX|Nifty Bank':'Nifty Bank'};
const sum=xs=>xs.some(x=>x==null)?null:xs.reduce((a,b)=>a+b,0);

function what(t){
  if(!t.legs) return `${t.direction>0?'Bought':'Sold short'} ${t.qty}`;
  const [a,b]=JSON.parse(t.legs);
  return `Bought ${a.strike} ${a.kind}, sold ${b.strike} ${b.kind}, ${t.qty} units`;
}

// Both desks describe their trades differently. These bring them to one shape for the tables below.
function stockDesk(d){
  const real=d.mode==='LIVE',markets=d.markets.filter(m=>!real||d.live.markets[m.code].used);
  const name=m=>`Stocks, ${country(m)}`;
  const rupees=(n,m)=>m==='US'&&Math.abs(n)>=0.005?(d.fx?n*d.fx.rate:null):n;
  return {id:'stocks'+d.mode,tab:'stocks',real,title:'Stocks',on:d.on,halted:d.halted,alerts:d.alerts,
    pnl:d.total_pnl_inr,day:sum(markets.map(m=>rupees(m.day_pnl,m.code))),
    notes:markets.filter(m=>m.choice).map(m=>`Automatic choice for ${country(m.code)}: ${m.choice.order?.length?m.choice.order.map(x=>d.strategies[x]||x).join(', then '):'cash, no new trades'}.`),
    open:d.positions.map(p=>({key:p.market+p.symbol,symbol:p.symbol,desk:name(p.market),what:`Bought ${p.qty}`,cur:currency(p.market),entry:p.entry,last:p.mark,at:p.mark_at,
      stop:p.stop,stopsOff:!!d.stops_off_until,target:p.target,pnl:(p.mark-p.entry)*p.qty-p.entry_charges,pnlCur:currency(p.market),
      state:p.frozen?'Needs your answer':p.exit_reason?'Selling when the market is open':''})),
    waiting:d.orders.filter(o=>WAITING[o.status]).map(o=>({key:o.id,symbol:o.symbol,desk:name(o.market),why:o.rationale,cur:currency(o.market),price:o.limit_price,qty:o.qty,status:WAITING[o.status]})),
    closed:d.trades.map(t=>({key:t.id,symbol:t.symbol,desk:name(t.market),what:`Bought ${t.qty}`,cur:currency(t.market),entry:t.entry,exit:t.exit,pnl:t.net,pnlCur:currency(t.market),why:t.reason,at:t.closed_at}))};
}
function scanner(d){
  const label=Object.fromEntries(d.styles.map(s=>[s.id,s.label]));
  const stopped=d.styles.filter(s=>s.stopped).map(s=>s.label);
  const row=t=>({key:t.id,symbol:t.symbol,desk:label[t.style],what:what(t),cur:currency(t.market),entry:t.entry,pnl:t.pnl,pnlCur:'INR'});
  return {id:'scanner',tab:'scanner',real:false,title:'Scanner',on:d.on,halted:d.halted,alerts:d.alerts,
    pnl:sum(d.styles.map(s=>s.pnl)),day:sum(d.styles.map(s=>s.day_pnl)),notes:stopped.length?[`Stopped after losses: ${stopped.join(', ')}.`]:[],
    open:d.open.map(t=>({...row(t),last:t.mark,at:t.mark_at,stop:t.stop,target:t.target,state:t.frozen?'Needs your answer':t.exit_reason?'Closing at the next live price':''})),
    waiting:(d.on&&!d.halted?d.styles:[]).flatMap(s=>s.setups.filter(x=>x.status==='WAITING').map(x=>({key:x.id,symbol:x.symbol,desk:s.label,why:x.why,cur:currency(x.market),price:x.price,status:'Waiting for its price'}))),
    closed:d.closed.map(t=>({...row(t),exit:t.exit,why:t.exit_reason,at:t.closed_at}))};
}

export function Dashboard({call,status,refresh,setTab,setError,setNotice}){
  const [desks,setDesks]=useState(null);
  const [ticks,setTicks]=useState({});
  const [failed,setFailed]=useState('');
  const [busy,setBusy]=useState(false);
  // Until real money has been used, there is no real book to show.
  const live=!!status.desks?.some(d=>d.book==='LIVE');
  const load=useCallback(async()=>{
    try{
      const [paper,real,scan,market]=await Promise.all([call('/api/stocks/overview?book=PAPER'),
        live?call('/api/stocks/overview?book=LIVE'):null,call('/api/scanner/overview'),call('/api/market/latest')]);
      setDesks([...(real?[stockDesk(real)]:[]),stockDesk(paper),scanner(scan)]);setTicks(market.ticks||{});setFailed('');
    }catch(e){setFailed(e.message)}
  },[call,live]);
  useEffect(()=>{load();const t=setInterval(load,5000);return()=>clearInterval(t)},[load]);

  async function act(path,body,done){
    setBusy(true);setError('');setNotice('');
    try{const r=await call(path,'POST',body);setNotice(done||r.message);await Promise.all([refresh(),load()]);}
    catch(e){setError(e.message)}finally{setBusy(false)}
  }
  const halted=(status.desks||[]).filter(d=>d.halted);
  const list=k=>(desks||[]).flatMap(d=>d[k].map(x=>({...x,tab:d.tab,real:d.real,id:d.id+x.key})));
  const open=list('open'),waiting=list('waiting');
  // The scanner keeps spare setups in case a better one doesn't fill, so only its first few are shown here.
  const spare=waiting.filter(t=>t.tab==='scanner').slice(5),shownWaiting=waiting.filter(t=>!spare.includes(t));
  const closed=list('closed').sort((a,b)=>new Date(b.at)-new Date(a.at)).slice(0,10);
  const problems=(desks||[]).flatMap(d=>d.alerts.filter(a=>a.level==='ERROR').map(a=>({...a,id:d.id+a.market+a.code,desk:d})));
  const tickRows=Object.entries(ticks);
  const name=x=><td><b>{x.symbol}</b> {x.real&&<span className="pill red">Real money</span>}<div className="muted small">{x.desk}</div></td>;

  return <>
    {failed&&<div className="error" role="alert">The trades couldn't be loaded: {failed}{desks&&'. The numbers below may be old.'}</div>}

    <section className="panel control-panel">
      <div className="control-row">
        <div><b>{halted.length?'Trading is halted':'Kill switch'}</b>
          <p className="muted">{halted.length?`Halted: ${halted.map(d=>`${d.id==='STOCKS'?'Stocks':'Scanner'} (${d.book==='LIVE'?'real':'paper'} money)`).join(', ')}. To trade again, clear the halt in that tab and turn it on.`
            :'Stops all new trades at once, on paper and with real money, and cancels waiting ones. Open trades keep their stops. It stays that way until you clear it.'}</p></div>
        <div className="actions">
          {[...new Set(halted.map(d=>d.id))].map(id=><button key={id} className="secondary" onClick={()=>setTab(id==='STOCKS'?'stocks':'scanner')}>Open {id==='STOCKS'?'Stocks':'Scanner'}</button>)}
          <button className="danger" style={{whiteSpace:'nowrap'}} disabled={busy} onClick={()=>act('/api/kill-switch',{})}><Power size={14}/> Kill switch</button>
        </div>
      </div>
      {problems.length>0&&<ul className="stock-alerts">{problems.map(a=><li key={a.id} className="bad"><b>{a.desk.title}{a.desk.real?', real money':''}, {country(a.market)}</b> {a.message}</li>)}</ul>}
    </section>

    {!desks?!failed&&<section className="panel"><p className="muted">Loading your trades…</p></section>:<>
      <div className="scan-styles">{desks.map(d=><section key={d.id} className={'panel'+(d.real?' real-book':'')}>
        <div className="panel-title"><span>{d.title}</span><span className={'pill '+(d.real?'red':'green')}>{d.real?'REAL MONEY':'Paper money'}</span></div>
        <div className="kv"><span>New trades</span><b className={d.halted?'red':''}>{d.halted?'Halted':d.on?'On':'Off'}</b></div>
        <div className="kv"><span>Result after costs</span><b className={tone(d.pnl)}>{signed(d.pnl)}</b></div>
        <div className="kv"><span>Since last close</span><b className={tone(d.day)}>{signed(d.day)}</b></div>
        <div className="kv"><span>Open trades</span><b>{d.open.length}</b></div>
        {d.notes.map(n=><p key={n} className="muted small">{n}</p>)}
        <button className="secondary" onClick={()=>setTab(d.tab)}>Open {d.title}</button>
      </section>)}</div>

      <section className="panel">
        <div className="panel-title"><span>Open trades ({open.length})</span></div>
        {open.length===0?<p className="muted">No open trades.</p>:
        <div className="table-wrap"><table><thead><tr><th>Name</th><th>Trade</th><th>Entry</th><th>Last price</th><th>Stop</th><th>Target</th><th>Result if closed now</th><th></th></tr></thead>
        <tbody>{open.map(t=><tr key={t.id}>{name(t)}<td>{t.what}</td><td>{money(t.entry,t.cur)}</td>
          <td>{money(t.last,t.cur)}<div className="muted small">{when(t.at)}</div></td><td>{money(t.stop,t.cur)}{t.stopsOff&&<div className="red small">Off</div>}</td><td>{money(t.target,t.cur)}</td>
          <td className={tone(t.pnl)}>{signed(t.pnl,t.pnlCur)}</td>
          <td>{t.state&&<div className="muted small">{t.state}</div>}<button className="secondary" onClick={()=>setTab(t.tab)}>Manage</button></td></tr>)}</tbody></table></div>}
      </section>

      <section className="panel">
        <div className="panel-title"><span>Trades waiting ({waiting.length})</span></div>
        {waiting.length===0?<p className="muted">None. Both desks look for trades after each market closes.</p>:
        <div className="table-wrap"><table><thead><tr><th>Name</th><th>Why</th><th>Quantity</th><th>Price</th><th>Status</th><th></th></tr></thead>
        <tbody>{shownWaiting.map(t=><tr key={t.id}>{name(t)}<td className="why">{t.why}</td><td>{t.qty??'—'}</td><td>{money(t.price,t.cur)}</td><td>{t.status}</td>
          <td><button className="secondary" onClick={()=>setTab(t.tab)}>{t.status===WAITING.PROPOSED?'Review':'Manage'}</button></td></tr>)}</tbody></table></div>}
        {spare.length>0&&<p className="muted small">The Scanner tab has {spare.length} more setups. It takes the best ones that fit its limits.</p>}
      </section>

      <section className="panel">
        <div className="panel-title"><span>Latest closed trades</span></div>
        {closed.length===0?<p className="muted">No closed trades yet.</p>:
        <div className="table-wrap"><table><thead><tr><th>Name</th><th>Trade</th><th>Entry</th><th>Exit</th><th>Result after costs</th><th>Why it closed</th><th>Closed</th></tr></thead>
        <tbody>{closed.map(t=><tr key={t.id}>{name(t)}<td>{t.what}</td><td>{money(t.entry,t.cur)}</td><td>{money(t.exit,t.cur)}</td>
          <td className={tone(t.pnl)}>{signed(t.pnl,t.pnlCur)}</td><td>{t.why}</td><td>{when(t.at)}</td></tr>)}</tbody></table></div>}
      </section>
    </>}

    <StopLossPanel books={status.stop_losses} call={call} refresh={refresh} setError={setError} setNotice={setNotice}/>

    <section className="panel">
      <div className="panel-title"><RadioTower/> NSE market feed <span className={'pill '+(status.feed?.state==='LIVE'?'green':'')}>{FEED[status.feed?.state]||'—'}</span>
        <button className="secondary" disabled={busy} onClick={()=>act('/api/market/connect',{instrument_keys:Object.keys(INDEX)},'The feed is reconnecting.')}>Reconnect</button></div>
      <p className="muted small">It connects by itself.{status.feed?.opens_at&&` NSE opens ${when(status.feed.opens_at)} your time.`}</p>
      {tickRows.length===0?<p className="muted">No prices received yet.</p>:
      <div className="table-wrap"><table><thead><tr><th>Index</th><th>Last price</th><th>Received</th></tr></thead>
      <tbody>{tickRows.map(([k,v])=><tr key={k}><td>{INDEX[k]||k}</td><td>{Number(v.ltp).toLocaleString('en-IN')}</td><td>{when(v.received_at)}</td></tr>)}</tbody></table></div>}
    </section>

    <ResearchPanels call={call} status={status} refresh={refresh} setError={setError} setNotice={setNotice}/>
  </>;
}
