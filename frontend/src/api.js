// One place for API calls. The dashboard and the API share one address, so the session cookie is sent by itself.
let onSignedOut=()=>{};
let askForCode=async()=>false;
export function setAuthHandlers(handlers){({onSignedOut,askForCode}=handlers)}

export async function call(path,method='GET',body,retried=false){
  const r=await fetch(path,{method,credentials:'same-origin',headers:{'Content-Type':'application/json'},
    ...(body!==undefined?{body:JSON.stringify(body)}:{})});
  const j=await r.json().catch(()=>({}));
  if(r.ok) return j;
  if(r.status===401&&!['/api/auth/login','/api/auth/setup/start','/api/auth/setup/finish'].includes(path)) onSignedOut();
  if(r.status===403&&r.headers.get('X-Trabot-MFA')&&!retried&&await askForCode()) return call(path,method,body,true);
  const detail=Array.isArray(j.detail)?j.detail.map(d=>`${d.loc?.at(-1)}: ${d.msg}`).join('; '):j.detail;
  throw Error(detail||`Request failed (${r.status})`);
}
