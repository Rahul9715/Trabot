import React,{useCallback,useEffect,useState} from 'react';
import {NumberField,SaveBar,useEdits} from './SettingsForm.jsx';
import {StockScore} from './StockScore.jsx';

const money=(n,cur)=>n==null?'—':(cur==='USD'?'$':'₹')+Math.abs(Number(n)).toLocaleString(cur==='USD'?'en-US':'en-IN',{minimumFractionDigits:2,maximumFractionDigits:2});
const signed=(n,cur)=>n==null?'—':(n<0?'−':'+')+money(n,cur);
const tone=n=>n==null||Math.abs(n)<0.005?'':n<0?'red':'green-text';
const when=t=>t?new Date(t).toLocaleString([],{weekday:'short',day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'}):'—';
const CUR={IN:'INR',US:'USD'};
const STATUS={PROPOSED:'Needs your approval',APPROVED:'Approved, waiting for the open',SENT:'Sent to Upstox',FILLED:'Bought',REJECTED:'Not taken',EXPIRED:'Expired',CANCELLED:'Cancelled'};
const rs=n=>'₹'+Number(n).toLocaleString('en-IN');
const RISK='The loss if the stop is hit, not the money used. With ₹500 here and a stop 5% below the price, a trade uses about ₹10,000.';
const FIELDS=[
  ['capital','Capital (₹)',1000],['risk_per_trade','Most you plan to lose on one trade (₹, before costs)',50],['daily_loss_limit','Daily loss limit (₹)',50],
  ['max_positions','Max open positions',1],['max_entries_per_day','Max new trades per day',1],
];

// What the buttons and forms of one book do. Shared by the Stocks tab and the Dashboard.
export function useStockActions(call,d,load){
  const [busy,setBusy]=useState(false);
  const [err,setErr]=useState('');
  const [note,setNote]=useState('');
  async function act(path,body,done,method='POST'){
    setBusy(true);setErr('');setNote('');
    // Always name the book on screen, so a click can't land on the other one.
    const url='/api/stocks'+path+(path.startsWith('/live/')?'':`?book=${d.mode}`);
    try{await call(url,method,body??{});setNote(done);await load();return true;}
    catch(e){setErr(e.message);return false;}finally{setBusy(false)}
  }
  const sendSettings=async changes=>{await call('/api/stocks'+(d.mode==='LIVE'?'/live/settings':'/settings'),'PATCH',changes);await load()};
  return {busy,err,note,setErr,act,sendSettings};
}

export function StocksTab({call}){
  const [d,setD]=useState(null);
  const [lost,setLost]=useState(''); // a failed refresh, which the next good one clears
  const [view,setView]=useState(null); // null follows whichever book is switched on
  const load=useCallback(async()=>{
    try{setD(await call('/api/stocks/overview'+(view?`?book=${view}`:'')));setLost('');}catch(e){setLost(e.message);}
  },[view]);
  useEffect(()=>{load();const t=setInterval(load,4000);return()=>clearInterval(t)},[load]);
  const {busy,err,note,setErr,act,sendSettings}=useStockActions(call,d,load);
  if(!d) return <section className="panel">{lost?<div className="error">{lost}</div>:<p className="muted">Loading the stock desk…</p>}</section>;

  const real=d.mode==='LIVE',live=d.live;
  // The real book lists only markets that have used real money.
  const shown=d.markets.filter(m=>!real||live.markets[m.code].used);
  const waiting=d.orders.filter(o=>['PROPOSED','APPROVED','SENT'].includes(o.status));
  const past=d.orders.filter(o=>!waiting.includes(o));
  return <>
    {lost&&<div className="error" role="alert">This page couldn't be refreshed: {lost}</div>}
    {err&&<div className="error" role="alert">{err}</div>}
    {note&&<div className="notice" role="status">{note}</div>}

    <LivePanel d={d} act={act} busy={busy} call={call} setErr={setErr} setView={setView}/>

    <StockControls d={d} act={act} busy={busy}/>

    <div className="stock-markets">{shown.map(m=><MarketCard key={m.code} m={m} fx={d.fx} badge={real?'Real money':live.markets[m.code].active?'Now on real money: no new paper trades':''}/>)}</div>

    <section className="panel">
      <div className="panel-title"><span>Trades waiting ({waiting.length})</span></div>
      {waiting.length===0?<p className="muted">None. The desk looks for trades after each market closes, for the next morning's open.</p>:
      <div className="table-wrap"><table><thead><tr><th>Stock</th><th>Why</th><th>Quantity</th><th>Pay up to</th><th>For session</th><th>Status</th><th></th></tr></thead>
      <tbody>{waiting.map(o=><tr key={o.id}>
        <td><b>{o.symbol}</b><div className="muted small">{o.market==='IN'?'India':'US'}</div></td>
        <td className="why">{o.rationale}</td><td>{o.status==='SENT'?o.qty:`up to ${o.qty}`}</td><td>{money(o.limit_price,CUR[o.market])}</td><td>{o.session_day}</td>
        <td>{STATUS[o.status]}{o.note&&<div className="muted small">{o.note}</div>}</td>
        <td><div className="actions">
          {o.status==='PROPOSED'&&<button disabled={busy||!d.on||(!real&&live.markets[o.market].active)} onClick={()=>act(`/orders/${o.id}/decision`,{approve:true},`${o.symbol} approved.`)}>Approve</button>}
          <button className="secondary" disabled={busy||o.status==='SENT'} onClick={()=>act(`/orders/${o.id}/decision`,{approve:false},`${o.symbol} declined.`)}>Decline</button></div></td>
      </tr>)}</tbody></table></div>}
      {waiting.length>0&&<p className="muted small">The quantity is worked out again at the purchase, within your limits. Trabot buys the best ones first, until your limit on open trades or new trades per day is reached.</p>}
    </section>

    <section className="panel">
      <div className="panel-title"><span>Open positions ({d.positions.length})</span></div>
      {d.stops_off_until&&<p className="red small">Stop-losses are OFF until {when(d.stops_off_until)} your time. Turn them on in the Dashboard tab.</p>}
      {d.positions.length===0?<p className="muted">No open positions.</p>:
      <div className="table-wrap"><table><thead><tr><th>Stock</th><th>Quantity</th><th>Bought at</th><th>Last price</th><th>Stop, trailing</th><th>Target</th><th>P&amp;L if sold now</th><th></th></tr></thead>
      <tbody>{d.positions.map(p=>{const c=CUR[p.market],pnl=p.net_now;return <tr key={p.market+p.symbol}>
        <td><b>{p.symbol}</b><div className="muted small">{p.market==='IN'?'India':'US'}</div></td><td>{p.qty}</td><td>{money(p.entry,c)}</td>
        <td>{money(p.mark,c)}<div className="muted small">{when(p.mark_at)}</div></td><td>{money(p.stop,c)}{d.stops_off_until&&<div className="red small">Off</div>}
          {real&&(p.at_broker?<div className="small">At Upstox: {money(p.at_broker.stop,c)}</div>:<div className="red small">Only Trabot watches it</div>)}</td>
        <td>{p.target?money(p.target,c):'None'}{real&&p.target&&<div className="muted small">{p.at_broker?.target?'At Upstox':'Trabot watches it'}</div>}</td>
        <td className={tone(pnl)}>{signed(pnl,c)}</td>
        <td>{p.frozen?<SplitForm p={p} real={real} act={act} busy={busy}/>:p.exit_reason?<span className="muted small">Selling when the market is open: {p.exit_reason}</span>
          :<button className="secondary" disabled={busy} onClick={()=>act(`/positions/${p.market}/${encodeURIComponent(p.symbol)}/close`,{},`${p.symbol} will be sold at the next live price.`)}>Sell</button>}</td>
      </tr>})}</tbody></table></div>}
    </section>

    <section className="panel">
      <div className="panel-title"><span>Closed trades ({d.trades.length})</span></div>
      {d.trades.length===0?<p className="muted">No closed trades yet.</p>:
      <div className="table-wrap"><table><thead><tr><th>Stock</th><th>Quantity</th><th>Bought at</th><th>Sold at</th><th>Costs</th><th>Net P&amp;L</th><th>Why it closed</th><th>Closed</th></tr></thead>
      <tbody>{d.trades.map(t=>{const c=CUR[t.market];return <tr key={t.id}><td><b>{t.symbol}</b></td><td>{t.qty}</td><td>{money(t.entry,c)}</td><td>{money(t.exit,c)}</td>
        <td>{money(t.charges,c)}</td><td className={tone(t.net)}>{signed(t.net,c)}</td><td>{t.reason}</td><td>{when(t.closed_at)}</td></tr>})}</tbody></table></div>}
      {past.length>0&&<details className="sources"><summary>Earlier suggestions ({past.length})</summary><ul className="small">{past.map(o=>
        <li key={o.id}>{o.session_day} {o.symbol}: {STATUS[o.status]}{o.note?`. ${o.note}`:''}</li>)}</ul></details>}
    </section>

    <StockScore call={call}/>

    <SettingsPanel key={d.mode} d={d} send={sendSettings} busy={busy}/>
  </>;
}

// On or off, approval or automatic, and halt, for the book in d.
export function StockControls({d,act,busy,alerts=true}){
  const [askAuto,setAskAuto]=useState(false);
  const real=d.mode==='LIVE',live=d.live,auto=d.settings.mode==='AUTO';
  const waiting=d.orders.filter(o=>['PROPOSED','APPROVED','SENT'].includes(o.status));
  const stops=real&&!(live.allowed&&live.login_until&&!live.broker_orders.some(o=>o.needs_input))?'Some real positions are NOT protected by stops until the problems below are fixed.'
    :d.stops_off_until?'Stop-losses are off.':'Open positions are still protected by their stops.';
  const asks=waiting.filter(o=>o.status==='PROPOSED').length;
  const setMode=(mode,done)=>act(real?'/live/settings':'/settings',{mode},done,'PATCH');
  function pickMode(mode){
    if(mode==='SEMI'){setAskAuto(false);return real?act('/live/ask-first',{},'Approval mode is on.'):setMode(mode,'Approval mode is on.');}
    if(real) return setAskAuto(true);  // never on one key press
    setMode(mode,`Automatic mode is on.${asks?` ${asks} waiting trade${asks===1?' was':'s were'} approved.`:''}`);
  }
  return <section className={'panel'+(real?' real-book':'')}>
      <div className="control-row">
        <div>
          <b>Stock desk is {d.halted?'halted':d.on?'on':'off'}</b> <span className={'pill '+(real?'red':'green')}>{real?'REAL MONEY':'Paper money'}</span>
          <p className="muted">{d.halted?d.halted+'. '+stops
            :!d.on?'Off means no new trades. '+stops
            :auto?`Automatic: it places its own ${real?'REAL':'paper'} trades within your limits.`
            :'Approval: it suggests trades after each close, and you approve them.'}</p>
        </div>
        <div className="actions">
          <select className="mode-select stock-mode" aria-label="Trading mode" value={d.settings.mode} disabled={busy}
            onChange={e=>pickMode(e.target.value)}>
            <option value="SEMI">Approval: I approve each trade</option><option value="AUTO">Automatic: trade within my limits</option>
          </select>
          {d.halted?<button disabled={busy} onClick={()=>act(real?'/live/halt/clear':'/halt/clear',{},'Halt cleared. The desk stays off until you turn it on.')}>Clear halt</button>
            :<button className={d.on?'secondary':''} disabled={busy||(!d.on&&real&&!live.active)} onClick={()=>act(real&&!d.on?'/live/switch-on':'/switch',{on:!d.on},d.on?'Desk turned off.':'Desk turned on.')}>{d.on?'Turn off':'Turn on'}</button>}
          {!d.halted&&<button className="danger" disabled={busy} onClick={()=>act('/halt',{},'Desk halted. Waiting trades were cancelled.')}>Halt now</button>}
        </div>
      </div>
      {real&&askAuto&&!auto&&<div role="group" aria-label="Confirm automatic mode">
        <p className="small">From now on Trabot places REAL orders without asking you, up to {rs(live.max_order_inr)} an order and {live.max_buys_per_day} purchases in 24 hours, within the limits below.</p>
        {asks>0&&<p className="small">These waiting trades still need your approval: {waiting.filter(o=>o.status==='PROPOSED').map(o=>`${o.symbol}, up to ${o.qty} at ${money(o.limit_price,CUR[o.market])} or less`).join('; ')}.</p>}
        <button className="danger" disabled={busy} onClick={async()=>{if(await setMode('AUTO','Automatic mode is on for real money.')) setAskAuto(false)}}>Place real orders automatically</button>{' '}
        <button className="secondary" onClick={()=>setAskAuto(false)}>Keep approving each trade</button></div>}
      {alerts&&d.alerts.length>0&&<ul className="stock-alerts">{d.alerts.map(a=><li key={a.market+a.code} className={a.level==='ERROR'?'bad':''}>
        <b>{a.market==='IN'?'India':'US'}</b> {a.message}</li>)}</ul>}
  </section>;
}

function MarketCard({m,fx,badge}){
  const a=m.account,c=a.currency,s=m.last_scan;
  return <section className="panel">
    <div className="panel-title"><span>{m.name}</span><span className={'pill '+(m.is_open?'green':'')}>{m.is_open?'Open':'Closed'}</span></div>
    <p className="muted small">{badge&&<b>{badge} · </b>}{m.is_open?`Closes ${when(m.closes_at)}`:`Opens ${when(m.opens_at)}`} your time{m.locked_today?' · Daily loss limit reached, no new trades today':''}</p>
    <div className="kv"><span>Value</span><b>{money(a.equity,c)}{c==='USD'&&a.equity_inr!=null&&<span className="muted small"> ({money(a.equity_inr)})</span>}</b></div>
    <div className="kv"><span>Total P&amp;L after costs</span><b className={tone(a.pnl)}>{signed(a.pnl,c)}</b></div>
    <div className="kv"><span>P&amp;L since last close</span><b className={tone(m.day_pnl)}>{signed(m.day_pnl,c)}</b></div>
    <div className="kv"><span>Cash ready to use</span><b>{money(a.settled_cash,c)}</b></div>
    {c==='USD'&&<p className="muted small">{fx?`$1 = ₹${fx.rate.toFixed(2)} (${fx.source}, ${fx.day})`:'Waiting for a USD/INR rate before adding dollars.'}</p>}
    <p className="muted small">{s?`Last check ${s.day}: ${s.checked} stocks, ${s.above_trend_pct}% in an uptrend, ${s.signals} signals. ${!s.healthy?`Fewer than half are in an uptrend, so ${s.plans?.some(p=>p.strategy==='NIFTY50'&&p.used)?'only the Nifty 50 fund can be bought':'no new trades'}.`:s.note||''}`:'No scan yet.'}</p>
    {m.choice&&<StrategyChoice c={m.choice}/>}
    {s?.plans&&<Plans plans={s.plans} c={c} healthy={s.healthy}/>}
    {s&&Object.keys(s.refused||{}).length>0&&<details className="sources"><summary>Skipped signals</summary><ul className="small">{Object.entries(s.refused).map(([k,v])=><li key={k}>{k}: {v}</li>)}</ul></details>}
  </section>;
}

const NICK={MOMENTUM:'Momentum',BREAKOUT:'Breakout',STEADY:'Steady climbers',PULLBACK:'Dip in an uptrend',SQUEEZE:'Quiet base breakout',SURGE:'Big move on volume',NIFTY50:'Nifty 50 fund'};
const pct=x=>x==null?'–':`${x>0?'+':''}${(x*100).toFixed(1)}%`;
const MONTH=m=>new Date(m+'-15').toLocaleString([],{month:'long',year:'numeric'});
function StrategyChoice({c}){
  return <div className="strategy-choice">
    <div className="kv"><span>Automatic choice for {MONTH(c.month)}</span><b>{c.order?.length?c.order.map(x=>NICK[x]||x).join(', then '):'Cash, no new trades'}</b></div>
    <details className="sources"><summary>Why, and how each strategy is doing</summary>
      <ul className="small">{c.verdicts.map(v=><li key={v.strategy}>{v.why}. {v.strategy==='NIFTY50'?'Counted as if the fund were always held.':c.tryouts[v.strategy]?.day?`Its try-out holds ${c.tryouts[v.strategy].open} stocks as of ${c.tryouts[v.strategy].day}.`:'Its live try-out starts with the next evening check.'}</li>)}</ul>
      <p className="muted small">Try-outs are pretend accounts that follow each strategy every day, whether or not it is chosen. The choice is made once a month, needs a clear lead over cash, and never touches the paper and real-money switch. Open positions stay, except that the Nifty 50 fund is sold when it is no longer chosen.</p>
    </details>
  </div>;
}

function Plans({plans,c,healthy}){
  return <details className="sources" open><summary>Trade plans for the next session</summary>
    {!healthy&&<p className="small">Fewer than half of the stocks are in an uptrend, so no stock strategy has a plan.</p>}
    <div className="table-wrap"><table className="small"><thead><tr><th>Strategy</th><th>Best trade</th><th>Past trades closed in profit</th><th>Usual win / loss</th><th>Planned loss</th><th>Average result</th></tr></thead>
      <tbody>{plans.map(p=><tr key={p.strategy}>
        <td><b>{NICK[p.strategy]||p.strategy}</b><div className={'small '+(p.used?'green':'muted')}>{p.used?'May trade':'Only watching'}</div></td>
        <td title={p.why}>{p.symbol?<>{p.symbol}<div className="muted small">up to {money(p.buy_below,c)}, stop {money(p.stop,c)}</div></>:<span className="muted">No trade</span>}</td>
        <td>{p.chance==null?'–':`${Math.round(p.chance*100)}%`}<div className="muted small">of {p.trades}{p.strategy==='NIFTY50'?' months':''}</div></td>
        <td>{pct(p.average_win)} / {pct(p.average_loss)}</td>
        <td>{p.symbol?money(p.risk,c):'–'}</td>
        <td className={p.expected==null?'':tone(p.expected)}>{p.expected==null?'–':signed(p.expected,c)}</td></tr>)}</tbody></table></div>
    <p className="muted small">Every strategy picks its best trade each evening. Percentages come from its own past trades over the last 36 months, after costs. "Average result" is what a trade of this size would have made on average, so a strategy that wins often can still show a loss. The Nifty 50 fund has no separate trades, so each month of holding it counts as one. "Planned loss" is the loss if the stop is hit, costs included. A price gap can make it larger.</p>
  </details>;
}

function SplitForm({p,real,act,busy}){
  const [ratio,setRatio]=useState('');
  return <div className="split-form"><p className="small red">{p.frozen}</p>
    <label className="small">New shares for each old share (1 = no split) <input type="number" min="0.01" step="any" value={ratio} onChange={e=>setRatio(e.target.value)}/></label>
    <button disabled={busy||!(Number(ratio)>0)} onClick={()=>act(`${real?'/live':''}/positions/${p.market}/${encodeURIComponent(p.symbol)}/split`,{ratio:Number(ratio)},`${p.symbol} is active again.`)}>Confirm</button></div>;
}

const NAMES={IN:'India',US:'United States'};

// setView: only for a page that shows one book at a time.
export function LivePanel({d,act,busy,call,setErr,setView}){
  const [asking,setAsking]=useState(null); // market waiting for confirmation
  const [typed,setTyped]=useState('');
  const live=d.live,real=d.mode==='LIVE';
  const close=()=>{setAsking(null);setTyped('')};
  async function toPaper(c){if(await act(`/live/off?market=${c}`,{},`${NAMES[c]} is back on paper. No new real trades there. Any real positions keep their stops.`))setView?.(null);}
  async function toReal(c){if(await act('/live/on',{market:c,confirm:typed},`${NAMES[c]} now uses REAL money, in approval mode.`)){close();setView?.('LIVE');}}
  async function login(){
    // Open the tab during the click, or the browser blocks it as a pop-up.
    const tab=window.open('','_blank');
    try{
      const r=await call('/api/broker/upstox/login');
      if(tab){tab.opener=null;tab.location=r.authorization_url;}else window.location=r.authorization_url;
    }catch(e){tab?.close();setErr(e.message);}
  }
  const open=live.broker_orders.filter(o=>o.status==='SENDING'||o.status==='WORKING');
  const held=Object.values(live.markets).some(m=>m.positions>0);
  return <section className="panel">
    <div className="control-row">
      <div>
        <b>Paper or real money</b>
        <p className="muted small">{live.login_until?`Upstox login is good until ${when(live.login_until)} your time.`
          :'Real money needs an Upstox login. It ends at 3:30 AM India time every day.'}</p>
        {!real&&live.alerts>0&&<p className="red small">The real-money desk has {live.alerts} problem{live.alerts===1?'':'s'}.</p>}
      </div>
      <div className="actions">
        <button className="secondary" disabled={busy} onClick={login}>Log in to Upstox</button>
        {setView&&(live.active||held||live.broker_orders.length>0||live.halted)&&
          <button className="secondary" onClick={()=>setView(real?'PAPER':'LIVE')}>{real?'Show paper trades':'Show real trades'}</button>}
      </div>
    </div>
    {Object.entries(live.markets).map(([c,m])=><div className="money-row" key={c}>
      <div className="control-row">
        <b>{NAMES[c]}</b>
        <div className="exec-switch" role="group" aria-label={`${NAMES[c]} money`}>
          <button className={'exec-btn'+(m.active?'':' active')} aria-pressed={!m.active} disabled={busy} onClick={()=>m.active?toPaper(c):close()}>Paper money</button>
          <button className={'exec-btn exec-btn-live'+(m.active?' active':'')} aria-pressed={m.active} disabled={busy} onClick={()=>{if(!m.active){setTyped('');setAsking(c)}}}>Real money</button>
        </div>
      </div>
      {!m.active&&m.positions>0&&<p className="red small">You still hold {m.positions} real position{m.positions===1?'':'s'} here. {live.allowed&&live.login_until?'Stops are still running.':'Stops are NOT running.'}</p>}
      {asking===c&&!m.active&&(live.blockers.length>0?<><p className="small">Before you can switch {NAMES[c]}:</p><ul className="small">{live.blockers.map(b=><li key={b}>{b}</li>)}</ul>
        {live.halted&&<button disabled={busy} onClick={()=>act('/live/halt/clear',{},'The real-money halt is cleared.')}>Clear the real-money halt</button>}</>:<>
        <p className="small">Trabot will send real {NAMES[c]} orders to your Upstox account. You can lose this money, and no strategy beat simply holding the same stocks in the backtests.
          The real-money desk goes to approval mode{m.used?'':', with your paper limits for this market'}. One buy can't exceed {money(live.max_order_inr)}, with at most {live.max_buys_per_day} buys in 24 hours across both markets.</p>
        <label className="small">Type REAL MONEY to confirm <input value={typed} onChange={e=>setTyped(e.target.value)}/></label>{' '}
        <button className="danger" disabled={busy||typed!=='REAL MONEY'} onClick={()=>toReal(c)}>Use real money for {NAMES[c]}</button>{' '}
        <button className="secondary" onClick={close}>Cancel</button></>)}
    </div>)}
    {real&&live.broker_orders.length>0&&<details className="sources" open={open.length>0}><summary>Orders sent to Upstox ({live.broker_orders.length})</summary>
      <ul className="small">{live.broker_orders.map(o=><li key={o.id}>{when(o.created_at)}: {o.side==='BUY'?'Buy':'Sell'} {o.qty} {o.symbol}{o.limit_price?` at up to ${money(o.limit_price,CUR[o.market])}`:' at market price'}. {
        o.status==='DONE'?`Filled ${o.filled_qty} at ${money(o.average_price,CUR[o.market])}`:o.status==='FAILED'?`Not filled. ${o.message}`:o.status==='WORKING'?'Open at Upstox':'Checking with Upstox'}
        {o.needs_input&&<OutcomeForm label="Quantity filled (0 if none)" busy={busy} zero
          save={(filled,price)=>act((`/live/orders/${o.id}/outcome`),{filled,price},'Recorded.')}/>}</li>)}</ul></details>}
    {real&&d.alerts.filter(a=>a.code.startsWith('shares:')).map(a=>{const s=a.code.slice(7);return <div key={a.market+s} className="split-form"><p className="small red">{a.message}</p>
      <OutcomeForm label={`${s} shares you sold`} busy={busy} save={(filled,price)=>act((`/live/positions/${a.market}/${encodeURIComponent(s)}/sold`),{filled,price},'Sale recorded.')}/></div>})}
  </section>;
}

function OutcomeForm({label,save,busy,zero}){
  const [qty,setQty]=useState(''),[price,setPrice]=useState('');
  const none=zero&&qty!==''&&Number(qty)===0;
  return <div className="split-form"><label className="small">{label} <input type="number" min="0" step="any" value={qty} onChange={e=>setQty(e.target.value)}/></label>
    <label className="small">Average price <input type="number" min="0" step="any" value={price} disabled={none} onChange={e=>setPrice(e.target.value)}/></label>
    <button disabled={busy||!(none||(Number(qty)>0&&Number(price)>0))} onClick={()=>save(Number(qty),none?0:Number(price))}>Record</button></div>;
}

export function SettingsPanel(props){
  const {d}=props,codes=Object.keys(d.live.markets).filter(c=>d.mode!=='LIVE'||d.live.markets[c].used);
  // A market that joins the real book brings its own limits, so the form starts again.
  return codes.length>0?<SettingsForm key={codes.join()} {...props} codes={codes}/>:null;
}

function SettingsForm({d,codes,send,busy}){
  const form=useEdits(d.settings),real=d.mode==='LIVE';
  const field=(code,k,label,step,help)=><NumberField key={k} problem={code&&problem(code,k)} label={label} step={step} value={form.get(code,k)} onChange={v=>form.set(code,k,v)} help={help}/>;
  const problem=(c,k)=>{
    const v=Number(form.get(c,k)),share={risk_per_trade:0.05,daily_loss_limit:0.2}[k],most=share*Number(form.get(c,'capital'));
    return share&&v>most?`Too high for this capital. Enter ${rs(Math.floor(most))} or less (${share*100}%).`:null;
  };
  const list=v=>Array.isArray(v)?v.join(' '):v;
  const save=edits=>send(Object.fromEntries(Object.entries(edits).map(([k,v])=>[k,typeof v?.symbols==='string'?{...v,symbols:v.symbols.split(/[\s,]+/).filter(Boolean)}:v])));
  return <section className="panel">
    <div className="panel-title"><span>{real?'Stocks: real-money limits and watchlists':'Stocks: limits and watchlists'}</span></div>
    <div className="config-grid">
      {field(null,'max_drawdown',`${real?'Halt everything':'Warn'} after losing this much from the peak (₹, at most ${rs(d.most_drawdown)})`,500,`${real?'':'Paper trading goes on. '}That is 30% of the ${real?'capital on real money':'capital of both markets'}.`)}
      {field(null,'max_cost_to_risk','Skip a trade if costs exceed this share of its risk (0.25 = 25%)',0.05)}
    </div>
    <div className="stock-markets">{codes.map(c=>{const overOrder=real&&Number(form.get(c,'capital'))/Number(form.get(c,'max_positions'))>d.live.max_order_inr;return <fieldset key={c} className="stock-fieldset"><legend>{c==='IN'?'India':'United States'}</legend>
      <label className="toggle-row"><input type="checkbox" checked={form.get(c,'enabled')} onChange={e=>form.set(c,'enabled',e.target.checked)}/> <span>Look for new trades here</span></label>
      {FIELDS.map(([k,label,step])=>field(c,k,label,step,k==='risk_per_trade'?RISK:k==='max_positions'&&overOrder?`The server allows at most ${rs(d.live.max_order_inr)} in one real order, so each trade stays below that.`:null))}
      <div className="config-field"><label>Strategy<select className="mode-select" value={form.get(c,'strategy')} onChange={e=>form.set(c,'strategy',e.target.value)}>
        {Object.entries(d.strategies).filter(([k])=>k!=='NIFTY50'||(c==='IN'&&!real)).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label></div>
      <div className="config-field"><label>Stocks to check<select className="mode-select" value={form.get(c,'universe')} onChange={e=>form.set(c,'universe',e.target.value)}>
        <option value="ALL">{c==='IN'?'All liquid NSE stocks (about 1,000)':'The 1,000 most traded US stocks'}</option><option value="LIST">Only my own list</option></select></label></div>
      {form.get(c,'universe')==='LIST'&&<div className="config-field"><label>My list<textarea rows="4" value={list(form.get(c,'symbols'))} onChange={e=>form.set(c,'symbols',e.target.value)}/></label></div>}
    </fieldset>})}</div>
    <SaveBar form={form} busy={busy} send={save} done="Settings saved."/>
  </section>;
}
