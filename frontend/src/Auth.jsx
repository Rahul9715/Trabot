import React,{useCallback,useEffect,useRef,useState} from 'react';
import {ShieldCheck,X} from 'lucide-react';
import {call,setAuthHandlers} from './api.js';
import './auth.css';

function Shell({title,children}){
  return <main className="auth-page"><section className="panel auth-card">
    <h1><span className="brand-mark">T</span>{title}</h1>{children}</section></main>;
}

function Field({label,hint,...props}){
  return <label className="auth-field"><span>{label}</span><input {...props}/>{hint&&<small className="muted">{hint}</small>}</label>;
}
const codeProps={inputMode:'numeric',autoComplete:'one-time-code',maxLength:7,required:true};

// Runs one form action at a time and shows its error next to the form.
function useAction(){
  const [busy,setBusy]=useState(false);const [error,setError]=useState('');
  const run=fn=>async e=>{e?.preventDefault();setBusy(true);setError('');try{await fn()}catch(x){setError(x.message)}finally{setBusy(false)}};
  return {busy,run,message:error&&<div className="error" role="alert">{error}</div>};
}

function RecoveryCodes({codes,onDone}){
  const [saved,setSaved]=useState(false);
  return <>
    <p className="muted">Save these recovery codes somewhere other than your phone. Each one signs you in once if you lose your phone. They are not shown again.</p>
    <ul className="recovery-codes">{codes.map(c=><li key={c}>{c}</li>)}</ul>
    <button type="button" className="secondary" onClick={()=>{
      const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([codes.join('\n')+'\n'],{type:'text/plain'}));
      a.download='trabot-recovery-codes.txt';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
    }}>Download as a file</button>
    <label className="toggle-row auth-check"><input type="checkbox" checked={saved} onChange={e=>setSaved(e.target.checked)}/> I have saved these codes</label>
    <button type="button" disabled={!saved} onClick={onDone}>Continue</button>
  </>;
}

function Setup({onDone}){
  const [setupCode,setSetupCode]=useState('');const [pair,setPair]=useState(null);
  const [password,setPassword]=useState('');const [again,setAgain]=useState('');const [code,setCode]=useState('');
  const [codes,setCodes]=useState(null);const {busy,run,message}=useAction();
  if(codes) return <Shell title="Save your recovery codes"><RecoveryCodes codes={codes} onDone={onDone}/></Shell>;
  if(!pair) return <Shell title="Set up your login">
    <p className="muted">Trabot printed a setup code when its backend started. It proves that you control the machine Trabot runs on.</p>
    <form onSubmit={run(async()=>setPair(await call('/api/auth/setup/start','POST',{setup_code:setupCode})))}>
      <Field label="Setup code" value={setupCode} onChange={e=>setSetupCode(e.target.value)} placeholder="XXXX-XXXX-XXXX-XXXX" autoComplete="off" required autoFocus/>
      {message}<button disabled={busy}>Continue</button>
    </form></Shell>;
  return <Shell title="Set up your login">
    <form onSubmit={run(async()=>{
      if(password!==again) throw Error('The two passwords do not match.');
      setCodes((await call('/api/auth/setup/finish','POST',{setup_code:setupCode,password,code})).recovery_codes);
    })}>
      <p className="muted">1. Scan this with Google Authenticator, Microsoft Authenticator or another authenticator app.</p>
      <img className="auth-qr" src={pair.qr} alt="QR code for your authenticator app"/>
      <details className="muted small"><summary>Can't scan it? Type this key instead</summary><code>{pair.secret.match(/.{1,4}/g).join(' ')}</code></details>
      <p className="muted">2. Choose a password and enter the 6-digit code the app shows.</p>
      <input type="hidden" name="username" autoComplete="username" value="owner"/>
      <Field label="Password" type="password" value={password} onChange={e=>setPassword(e.target.value)} autoComplete="new-password" minLength={12} required hint="At least 12 characters"/>
      <Field label="Password again" type="password" value={again} onChange={e=>setAgain(e.target.value)} autoComplete="new-password" required/>
      <Field label="Code from the app" value={code} onChange={e=>setCode(e.target.value)} {...codeProps}/>
      {message}<button disabled={busy}>{busy?'Checking…':'Create login'}</button>
    </form></Shell>;
}

function Login({onDone}){
  const [password,setPassword]=useState('');const [code,setCode]=useState('');const [recovery,setRecovery]=useState(false);
  const {busy,run,message}=useAction();
  return <Shell title="Sign in to Trabot">
    <form onSubmit={run(async()=>{try{await call('/api/auth/login','POST',{password,code})}catch(e){setCode('');throw e}await onDone()})}>
      <Field label="Password" type="password" value={password} onChange={e=>setPassword(e.target.value)} autoComplete="current-password" required autoFocus/>
      {recovery?<Field key="r" label="Recovery code" value={code} onChange={e=>setCode(e.target.value)} placeholder="XXXX-XXXX-XXXX-XXXX" autoComplete="off" required/>
        :<Field key="c" label="Code from your authenticator app" value={code} onChange={e=>setCode(e.target.value)} {...codeProps}/>}
      {message}<button disabled={busy}>{busy?'Checking…':'Sign in'}</button>
      <button type="button" className="link-button" onClick={()=>{setRecovery(!recovery);setCode('')}}>{recovery?'Use my authenticator app':"I don't have my phone"}</button>
    </form></Shell>;
}

function Dialog({title,onClose,children}){
  const ref=useRef(null);
  useEffect(()=>{ref.current?.showModal()},[]);
  return <dialog ref={ref} className="modal auth-dialog" onCancel={e=>{e.preventDefault();onClose()}} aria-label={title}>
    <div className="modal-header"><ShieldCheck size={20}/><b>{title}</b>
      <button type="button" className="modal-close secondary" aria-label="Close" onClick={onClose}><X size={16}/></button></div>
    {children}</dialog>;
}

function StepUp({onClose}){
  const [code,setCode]=useState('');const {busy,run,message}=useAction();
  return <Dialog title="Confirm it's you" onClose={()=>onClose(false)}>
    <form onSubmit={run(async()=>{try{await call('/api/auth/step-up','POST',{code})}catch(e){setCode('');throw e}onClose(true)})}>
      <p className="muted">This change needs a fresh code from your authenticator app.</p>
      <Field label="Code from the app" value={code} onChange={e=>setCode(e.target.value)} {...codeProps} autoFocus/>
      {message}<button disabled={busy}>Confirm</button>
    </form></Dialog>;
}

function Security({left,onClose,onSignedOut}){
  const [current,setCurrent]=useState('');const [next,setNext]=useState('');const [note,setNote]=useState('');const [codes,setCodes]=useState(null);
  const {busy,run,message}=useAction();
  if(codes) return <Dialog title="New recovery codes" onClose={onClose}><RecoveryCodes codes={codes} onDone={onClose}/></Dialog>;
  return <Dialog title="Login and security" onClose={onClose}>
    <form onSubmit={run(async()=>{setNote('');await call('/api/auth/password','POST',{current_password:current,new_password:next});
      setCurrent('');setNext('');setNote('Password changed. Other devices were signed out.')})}>
      <input type="hidden" name="username" autoComplete="username" value="owner"/>
      <Field label="Current password" type="password" value={current} onChange={e=>setCurrent(e.target.value)} autoComplete="current-password" required/>
      <Field label="New password" type="password" value={next} onChange={e=>setNext(e.target.value)} autoComplete="new-password" minLength={12} required hint="At least 12 characters"/>
      <button disabled={busy}>Change password</button>
    </form>
    {message}{note&&<div className="notice" role="status">{note}</div>}
    <div className="kv"><span>Unused recovery codes: {left}</span>
      <button type="button" className="secondary" disabled={busy} onClick={run(async()=>setCodes((await call('/api/auth/recovery-codes','POST')).recovery_codes))}>Replace codes</button></div>
    <div className="kv"><span>All phones and computers</span>
      <button type="button" className="secondary" disabled={busy} onClick={run(async()=>{await call('/api/auth/logout?everywhere=true','POST');onSignedOut()})}>Sign out everywhere</button></div>
  </Dialog>;
}

export function AuthGate({children}){
  const [status,setStatus]=useState(null);const [offline,setOffline]=useState(false);
  const [security,setSecurity]=useState(false);const [asking,setAsking]=useState(null);
  const pending=useRef(null);
  const load=useCallback(async()=>{try{setStatus(await call('/api/auth/status'));setOffline(false)}catch{setOffline(true)}},[]);
  const signedOut=useCallback(()=>{setSecurity(false);setStatus(s=>s&&{...s,signed_in:false})},[]);
  useEffect(()=>{
    document.documentElement.dataset.theme=localStorage.getItem('nse-theme')||'dark';
    // Requests that need a code at the same moment share one prompt.
    setAuthHandlers({onSignedOut:signedOut,askForCode:()=>{
      if(!pending.current){let done;pending.current=new Promise(r=>{done=r});setAsking({done})}
      return pending.current;
    }});
    load();
  },[load,signedOut]);
  useEffect(()=>{if(!offline) return;const t=setTimeout(load,3000);return()=>clearTimeout(t)});

  if(!status) return <Shell title="Trabot"><p className="muted">{offline?'Trabot’s backend is not answering. Trying again…':'Loading…'}</p></Shell>;
  if(!status.configured) return <Setup onDone={load}/>;
  if(!status.signed_in) return <Login onDone={load}/>;
  return <>
    <div className="auth-bar"><button type="button" className="link-button" onClick={async()=>{await load();setSecurity(true)}}>Security</button>
      <button type="button" className="link-button" onClick={()=>call('/api/auth/logout','POST').then(signedOut,load)}>Sign out</button></div>
    {children}
    {security&&<Security left={status.recovery_codes_left} onClose={()=>{setSecurity(false);load()}} onSignedOut={signedOut}/>}
    {asking&&<StepUp onClose={ok=>{asking.done(ok);pending.current=null;setAsking(null)}}/>}
  </>;
}
