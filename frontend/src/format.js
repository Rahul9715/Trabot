export const money=(n,cur='INR')=>n==null?'—':(cur==='USD'?'$':'₹')+Math.abs(Number(n)).toLocaleString(cur==='USD'?'en-US':'en-IN',{minimumFractionDigits:2,maximumFractionDigits:2});
export const signed=(n,cur)=>n==null?'—':(n<0?'−':'+')+money(n,cur);
export const tone=n=>n==null||Math.abs(n)<0.005?'':n<0?'red':'green-text';
export const when=t=>t?new Date(t).toLocaleString([],{weekday:'short',day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'}):'—';
export const country=m=>m==='US'?'US':'India';
export const currency=m=>m==='US'?'USD':'INR';
export const optionLegs=t=>JSON.parse(t.legs).map((g,i)=>`${g.side>0?(i?'bought':'Bought'):'sold'} ${g.strike} ${g.kind}`).join(', ');
