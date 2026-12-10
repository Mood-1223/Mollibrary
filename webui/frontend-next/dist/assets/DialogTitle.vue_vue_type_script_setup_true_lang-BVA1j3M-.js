import{A as W,aD as K,b9 as tt,ba as et,bb as ot,d as h,$ as E,bc as I,m as u,j as f,i as d,X as _,a7 as b,g as n,Y as L,az as st,Q as at,S as A,bd as nt,as as lt,at as rt,be as it,aH as w,h as P,bf as ct,e as dt,k as R,bg as ut,c as ft,aG as pt,_ as gt,f as ht,bh as _t}from"./index-BAo325qR.js";import{r as O}from"./index-VLzdrRmy.js";function $(e){const t=K(),s=Object.keys((t==null?void 0:t.type.props)??{}).reduce((a,r)=>{const i=(t==null?void 0:t.type.props[r]).default;return i!==void 0&&(a[r]=i),a},{}),o=et(e);return W(()=>{const a={},r=(t==null?void 0:t.vnode.props)??{};return Object.keys(r).forEach(i=>{a[tt(i)]=r[i]}),Object.keys({...s,...a}).reduce((i,c)=>(o.value[c]!==void 0&&(i[c]=o.value[c]),i),{})})}function T(e,t){const s=$(e),o=t?ot(t):{};return W(()=>({...s.value,...o}))}var yt=h({__name:"DialogClose",props:{asChild:{type:Boolean,required:!1},as:{type:[String,Object,Function],required:!1,default:"button"}},setup(e){const t=e;E();const s=I();return(o,a)=>(u(),f(n(L),b(t,{type:e.as==="button"?"button":void 0,onClick:a[0]||(a[0]=r=>n(s).onOpenChange(!1))}),{default:d(()=>[_(o.$slots,"default")]),_:3},16,["type"]))}}),V=yt,bt=h({__name:"DialogDescription",props:{asChild:{type:Boolean,required:!1},as:{type:[String,Object,Function],required:!1,default:"p"}},setup(e){const t=e;E();const s=I();return st(s,"descriptionId"),(o,a)=>(u(),f(n(L),b(t,{id:n(s).descriptionId}),{default:d(()=>[_(o.$slots,"default")]),_:3},16,["id"]))}}),mt=bt;/**
 * @license @lucide/vue v1.87.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const m={xmlns:"http://www.w3.org/2000/svg",width:24,height:24,viewBox:"0 0 24 24",fill:"none",stroke:"currentColor","stroke-width":2,"stroke-linecap":"round","stroke-linejoin":"round"};/**
 * @license @lucide/vue v1.87.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const F=(...e)=>{const t=new Set;for(const s of e)if(typeof s=="string")for(const o of s.split(/\s+/))o&&t.add(o);return[...t].join(" ")};/**
 * @license @lucide/vue v1.87.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */function j(e){return e!=null}function wt(e,t={}){var C,x;const s=t.attributeNames??{},o=l=>s[l]??l,a=e.size??e.width??m.width,r=e.size??e.height??m.height,i=((C=e.aliases)==null?void 0:C.filter(l=>typeof l=="string"&&l.trim()!=="").map(l=>`lucide-${l}`))??[],c=[...e.name?[`lucide-${e.name}`]:[],...i],k=((x=t.className)==null?void 0:x.split(" ").filter(Boolean))??[],v=t.includeDefaultClasses===!1?F(...k):F("lucide",...c,...k);let p=t.strokeWidth??m["stroke-width"];if(t.absoluteStrokeWidth){const l=Number(p)*Number(e.size??e.width??m.width)/Number(t.size??t.width??m.width);Number.isFinite(l)&&(p=l)}return["svg",{...Object.entries(m).reduce((l,[g,y])=>(l[o(g)]=y,l),{}),..."color"in t&&t.color&&{[o("stroke")]:t.color},..."size"in t&&j(t.size)&&{[o("width")]:t.size,[o("height")]:t.size},..."width"in t&&j(t.width)&&{[o("width")]:t.width},..."height"in t&&j(t.height)&&{[o("height")]:t.height},[o("stroke-width")]:p,...v&&{[o("class")]:v},[o("viewBox")]:`0 0 ${a} ${r}`,...t.hasA11yProp===!1?{[o("aria-hidden")]:"true"}:{},..."attributes"in t&&t.attributes},e.node.map(l=>{const[g,y,B]=l,S=t.nonScalingStroke?{[o("vector-effect")]:"non-scaling-stroke",...y}:y;return B?[g,S,B]:[g,S]})]}/**
 * @license @lucide/vue v1.87.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const kt=e=>{if(e==null||typeof e!="object")return!1;for(const t in e)if(Object.prototype.hasOwnProperty.call(e,t)&&(t.startsWith("aria-")||t==="role"||t==="title")&&e[t]!=null)return!0;return!1};/**
 * @license @lucide/vue v1.87.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const D=e=>e==="";/**
 * @license @lucide/vue v1.87.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const vt=e=>(e.match(/\d+[xX]\d+|[A-Z]?[a-z]+|[A-Z]|\d+/g)??[]).join("-").toLowerCase();/**
 * @license @lucide/vue v1.87.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Ct=Symbol("lucide-icons");function xt(){return at(Ct,{})}/**
 * @license @lucide/vue v1.87.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Bt=({name:e,iconNode:t,"icon-node":s,icon:o={name:e&&vt(e),node:t??s??[],size:24,aliases:[]},absoluteStrokeWidth:a,"absolute-stroke-width":r,nonScalingStroke:i,"non-scaling-stroke":c,strokeWidth:k,"stroke-width":v,size:p,width:z=p,height:C=p,color:x,...l},{slots:g})=>{var N;const{size:y,color:B,strokeWidth:S=2,absoluteStrokeWidth:q=!1,nonScalingStroke:X=!1,class:H=""}=xt(),M=D(a)||D(r)||a===!0||r===!0||q===!0,Z=D(i)||D(c)||i===!0||c===!0||X===!0;delete l.class;const G=(N=g.default)==null?void 0:N.call(g),[,Q,U=[]]=wt(o,{color:x??B,width:z??p??y,height:C??p??y,strokeWidth:k??v??S,absoluteStrokeWidth:M,nonScalingStroke:Z,className:H,hasA11yProp:kt(l),attributes:l});return A("svg",Q,[...U.map(([Y,J])=>A(Y,J)),...G??[]])};/**
 * @license @lucide/vue v1.87.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */function St(e,t=[]){const s=typeof e=="string"?{name:e,node:t}:e;return(o,{slots:a})=>A(Bt,{...o,icon:s},a.default?{default:a.default}:void 0)}/**
 * @license @lucide/vue v1.87.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Dt={name:"x",size:24,node:[["path",{d:"M18 6 6 18",key:"1bl5f8"}],["path",{d:"m6 6 12 12",key:"d8bk6v"}]]},Pt=St(Dt),$t=h({__name:"Dialog",props:{open:{type:Boolean},defaultOpen:{type:Boolean},modal:{type:Boolean},unmountOnHide:{type:Boolean}},emits:["update:open"],setup(e,{emit:t}){const a=T(e,t);return(r,i)=>(u(),f(n(nt),b({"data-slot":"dialog"},n(a)),{default:d(c=>[_(r.$slots,"default",lt(rt(c)))]),_:3},16))}}),Ot=h({__name:"DialogOverlay",props:{forceMount:{type:Boolean},asChild:{type:Boolean},as:{type:[String,Object,Function]},class:{type:[Boolean,null,String,Object,Array]}},setup(e){const t=e,s=O(t,"class");return(o,a)=>(u(),f(n(it),b({"data-slot":"dialog-overlay"},n(s),{class:n(w)("data-[state=open]:animate-in data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0 fixed inset-0 z-50 bg-black/80",t.class)}),{default:d(()=>[_(o.$slots,"default")]),_:3},16,["class"]))}}),zt=h({inheritAttrs:!1,__name:"DialogContent",props:{forceMount:{type:Boolean},disableOutsidePointerEvents:{type:Boolean},asChild:{type:Boolean},as:{},class:{type:[Boolean,null,String,Object,Array]},showCloseButton:{type:Boolean,default:!0}},emits:["escapeKeyDown","pointerDownOutside","focusOutside","interactOutside","openAutoFocus","closeAutoFocus"],setup(e,{emit:t}){const s=e,o=t,a=O(s,"class"),r=T(a,o);return(i,c)=>(u(),f(n(ut),null,{default:d(()=>[P(Ot),P(n(ct),b({"data-slot":"dialog-content"},{...i.$attrs,...n(r)},{class:n(w)("bg-background data-[state=open]:animate-in data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0 data-[state=closed]:zoom-out-95 data-[state=open]:zoom-in-95 fixed top-[50%] left-[50%] z-50 grid w-full max-w-[calc(100%-2rem)] translate-x-[-50%] translate-y-[-50%] gap-4 rounded-lg border p-6 shadow-lg duration-200 sm:max-w-lg",s.class)}),{default:d(()=>[_(i.$slots,"default"),e.showCloseButton?(u(),f(n(V),{key:0,"data-slot":"dialog-close",class:"ring-offset-background focus:ring-ring data-[state=open]:bg-accent data-[state=open]:text-muted-foreground absolute top-4 right-4 rounded-xs opacity-70 transition-opacity hover:opacity-100 focus:ring-2 focus:ring-offset-2 focus:outline-hidden disabled:pointer-events-none [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4"},{default:d(()=>[P(n(Pt)),c[0]||(c[0]=dt("span",{class:"sr-only"},"Close",-1))]),_:1})):R("",!0)]),_:3},16,["class"])]),_:3}))}}),Nt=h({__name:"DialogDescription",props:{asChild:{type:Boolean},as:{type:[String,Object,Function]},class:{type:[Boolean,null,String,Object,Array]}},setup(e){const t=e,s=O(t,"class"),o=$(s);return(a,r)=>(u(),f(n(mt),b({"data-slot":"dialog-description"},n(o),{class:n(w)("text-muted-foreground text-sm",t.class)}),{default:d(()=>[_(a.$slots,"default")]),_:3},16,["class"]))}}),Ft=h({__name:"DialogFooter",props:{class:{type:[Boolean,null,String,Object,Array]},showCloseButton:{type:Boolean,default:!1}},setup(e){const t=e;return(s,o)=>(u(),ft("div",{"data-slot":"dialog-footer",class:pt(n(w)("flex flex-col-reverse gap-2 sm:flex-row sm:justify-end",t.class))},[_(s.$slots,"default"),e.showCloseButton?(u(),f(n(V),{key:0,"as-child":""},{default:d(()=>[P(n(gt),{variant:"outline"},{default:d(()=>[...o[0]||(o[0]=[ht(" Close ",-1)])]),_:1})]),_:1})):R("",!0)],2))}}),Wt=h({__name:"DialogTitle",props:{asChild:{type:Boolean},as:{type:[String,Object,Function]},class:{type:[Boolean,null,String,Object,Array]}},setup(e){const t=e,s=O(t,"class"),o=$(s);return(a,r)=>(u(),f(n(_t),b({"data-slot":"dialog-title"},n(o),{class:n(w)("text-lg leading-none font-semibold",t.class)}),{default:d(()=>[_(a.$slots,"default")]),_:3},16,["class"]))}});export{$t as _,T as a,zt as b,St as c,Wt as d,Nt as e,Ft as f,$ as u};
