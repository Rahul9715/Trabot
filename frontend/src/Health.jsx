import React from 'react';
import {country,when} from './format.js';

const MINUTE=60000;
const NEWS_OLD=75*MINUTE;      // it refreshes every 15 minutes around market hours and about every 50 otherwise
const ENGINE_OLD=180;          // seconds
const LABEL={good:'OK',wait:'Waiting',warn:'Needs attention',bad:'Problem'};
const day=d=>new Date(d+'T12:00').toLocaleDateString([],{weekday:'short',day:'numeric',month:'short'});

function feed({state,opens_at}={}){
  if(state==='LIVE') return ['good','Live prices are arriving'];
  if(state==='MARKET_CLOSED') return ['good',`Connected. NSE is closed${opens_at?` and opens ${when(opens_at)} your time`:''}`];
  if(state==='WAITING') return ['wait','Connected, waiting for the first price'];
  if(state==='NO_TOKEN') return ['warn','Add your Upstox Analytics Token on the server'];
  return ['warn','Not connected. It tries again by itself'];
}
function news(s){
  const at=s.intelligence_updated_at,old=!at||Date.now()-new Date(at)>NEWS_OLD;
  if(s.intelligence_status==='ERROR') return ['warn',`The last refresh failed, and it tries again by itself. Trading doesn't depend on it`];
  if(!at) return ['wait','The first refresh is on its way'];
  return old?['warn',`Last updated ${when(at)}. Trading doesn't depend on it`]:['good',`Updated ${when(at)}`];
}
function engine(health){
  if(!health) return ['wait','Checking'];
  const ages=[...Object.values(health.stock_engine_age_seconds||{}),...Object.values(health.scanner_age_seconds||{})];
  if(!ages.length) return ['bad','Switched off on the server, so stops are not checked'];
  if(ages.some(a=>a==null)) return ['wait','Starting'];
  const most=Math.max(...ages);
  return most>ENGINE_OLD?['bad',`Last check was ${Math.round(most/60)} minutes ago, so stops may not be checked`]:['good','Checks prices, stops and limits all the time'];
}
function trading(d,name){
  if(d.halted) return ['bad',`Halted: ${d.halted}. Press Clear halt, then Turn on`];
  return d.on?['good',name==='Scanner'?'On, trades on paper by itself':d.settings.mode==='AUTO'?'On, trades by itself within your limits':'On, asks you to approve each trade']:['warn','Off, so no new trades. Press Turn on'];
}
// Prices for one market, from the evening checks of both desks.
function prices(code,stocks,scan){
  const m=stocks.markets.find(x=>x.code===code);
  const wrong=[...stocks.alerts,...scan.alerts].find(a=>a.market===code&&['scan','setup','quotes','calendar','fx'].includes(a.code));
  if(wrong) return ['warn',wrong.message];
  return m?.last_scan?['good',`Last full check: ${day(m.last_scan.day)}. ${m.is_open?'Market is open':`Market opens ${when(m.opens_at)} your time`}`]:['wait','The first check runs after the market closes'];
}
function stops(books){
  const off=books.find(b=>b.off_until);
  return off?['warn',`Off for ${off.book==='LIVE'?'REAL':'paper'} money until ${when(off.off_until)} your time`]:['good','On for the Stocks tab. Scanner trades have their own'];
}
function losses(books,scan){
  const hit=[...books.flatMap(b=>b.markets.filter(m=>m.locked_today).map(m=>`${country(m.code)} stocks${b.mode==='LIVE'?' (real money)':''}`)),...scan.styles.filter(s=>s.locked_today).map(s=>s.label)];
  const fell=[...books,scan].flatMap(d=>d.alerts).filter(a=>a.code.startsWith('drawdown'));
  if(hit.length) return ['warn',`Daily limit reached: ${hit.join(', ')}. New trades start again next session`];
  return fell.length?['warn',fell.map(a=>a.message).join(' ')]:['good','None reached'];
}
function login(live){
  return live.login_until?['good',`Good until ${when(live.login_until)} your time`]:['bad','Log in to Upstox, or real trades and their stops can\'t run'];
}

// Rows of [name, colour, text]. Exported for the headline.
export function checks({status,health,books,scan}){
  const paper=books.at(-1),real=books.find(b=>b.mode==='LIVE');
  const errors=[...books,scan].flatMap(d=>d.alerts).filter(a=>a.level==='ERROR');
  return [
    ['Stocks desk',...trading(paper,'Stocks')],
    ...(real&&(real.live.active||real.positions.length)?[['Stocks desk, REAL money',...trading(real,'Stocks')],['Upstox login',...login(real.live)]]:[]),
    ['Scanner',...trading(scan,'Scanner')],
    ['Trading engine',...engine(health)],
    ['NSE price feed',...feed(status.feed)],
    ['India prices',...prices('IN',paper,scan)],
    ['US prices',...prices('US',paper,scan)],
    ['Stop-losses',...stops(status.stop_losses||[])],
    ['Loss limits',...losses(books,scan)],
    ['Global news',...news(status)],
    ['Open problems',...(errors.length?['bad',`${errors.length}, listed below`]:['good','None'])],
  ];
}

export function Health(props){
  const rows=checks(props),open=rows.filter(([,c])=>c==='warn'||c==='bad'),waiting=rows.some(([,c])=>c==='wait');
  const colour=open.some(([,c])=>c==='bad')?'bad':open.length?'warn':waiting?'wait':'good';
  return <section className="panel" id="status">
    <div className="panel-title"><span>System status</span><span className={'pill health-'+colour}>{open.length?`${open.length} ${open.length===1?'item needs':'items need'} attention`:waiting?'Getting ready':'All good'}</span></div>
    <ul className="health">{rows.map(([name,c,text])=><li key={name} className={'health-'+c}>
      <i aria-hidden="true"/><div><b>{name}</b> <span className="health-word">{LABEL[c]}</span><div className="muted small">{text}.</div></div></li>)}</ul>
  </section>;
}
