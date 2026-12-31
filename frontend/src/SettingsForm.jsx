import React,{useState} from 'react';

// What you typed, kept apart from the saved values. Untouched fields always show what is saved now, and only
// touched ones are sent, so a page left open can't undo a change made somewhere else.
export function useEdits(saved){
  const [edits,setEdits]=useState({});
  const [result,setResult]=useState(null);
  const [busy,setBusy]=useState(false);
  const get=(group,k)=>group?(edits[group]?.[k]??saved[group][k]):(edits[k]??saved[k]);
  const set=(group,k,v)=>{setResult(null);setEdits(e=>group?{...e,[group]:{...e[group],[k]:v}}:{...e,[k]:v})};
  async function save(send,done='Saved.'){
    setBusy(true);setResult(null);
    try{await send(numbers(edits));setEdits({});setResult({ok:true,text:done});}
    catch(e){setResult({ok:false,text:e.message});}
    finally{setBusy(false)}
  }
  return {get,set,save,busy,result,dirty:Object.keys(edits).length>0,undo:()=>{setEdits({});setResult(null)}};
}

// Number fields give text. An empty one becomes null, which the server refuses with "must be a number".
export const number=v=>String(v).trim()===''?null:Number(v);
const numbers=edits=>Object.fromEntries(Object.entries(edits).map(([k,v])=>[k,v&&typeof v==='object'&&!Array.isArray(v)?numbers(v):typeof v==='string'&&!TEXT.has(k)?number(v):v]));
const TEXT=new Set(['strategy','universe','symbols','mode']);

// problem: why the server will refuse this value, shown beside the field it is about.
export function NumberField({label,value,onChange,step,help,problem}){
  return <div className="config-field"><label>{label}<input type="number" min="0" step={step} value={value} aria-invalid={!!problem} onChange={e=>onChange(e.target.value)}/></label>{problem&&<span className="small red" role="alert">{problem}</span>}{help&&<span className="small">{help}</span>}</div>;
}

export function Result({result}){
  return result&&<div className={result.ok?'notice':'error'} role={result.ok?'status':'alert'}>{result.text}</div>;
}

export function SaveBar({form,busy,send,done}){
  return <div className="save-bar"><Result result={form.result}/>
    <div className="actions"><button disabled={busy||form.busy||!form.dirty} onClick={()=>form.save(send,done)}>{form.busy?'Saving…':'Save'}</button>
      <button className="secondary" disabled={!form.dirty} onClick={form.undo}>Undo changes</button></div></div>;
}
