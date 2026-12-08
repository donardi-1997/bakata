// Bound simultaneous guest contexts; wait for every viewport even if one rejects.
// A rejected context must not close the shared browser while another is running.
const WIDTHS = Object.freeze([320,768,1440]);

export async function runCartViewports(run, concurrency=1) {
  if(typeof run!=='function'||![1,2].includes(concurrency)) {
    throw new TypeError('Expected cart runner and concurrency 1 or 2');
  }
  const outcomes=[];
  for(let index=0;index<WIDTHS.length;index+=concurrency) {
    const batch=WIDTHS.slice(index,index+concurrency);
    outcomes.push(...await Promise.allSettled(batch.map(width=>Promise.resolve().then(()=>run(width)))));
  }
  return outcomes;
}
