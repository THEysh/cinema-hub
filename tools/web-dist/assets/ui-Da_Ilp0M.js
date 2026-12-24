import{R as m,a as ho,r as c,j as R,b as Pe,c as rn}from"./vendor-Bwn_Z2Ro.js";function po(e){if(typeof document>"u")return;let t=document.head||document.getElementsByTagName("head")[0],n=document.createElement("style");n.type="text/css",t.appendChild(n),n.styleSheet?n.styleSheet.cssText=e:n.appendChild(document.createTextNode(e))}const mo=e=>{switch(e){case"success":return go;case"info":return ko;case"warning":return bo;case"error":return wo;default:return null}},yo=Array(12).fill(0),vo=({visible:e,className:t})=>m.createElement("div",{className:["sonner-loading-wrapper",t].filter(Boolean).join(" "),"data-visible":e},m.createElement("div",{className:"sonner-spinner"},yo.map((n,o)=>m.createElement("div",{className:"sonner-loading-bar",key:`spinner-bar-${o}`})))),go=m.createElement("svg",{xmlns:"http://www.w3.org/2000/svg",viewBox:"0 0 20 20",fill:"currentColor",height:"20",width:"20","aria-hidden":"true"},m.createElement("path",{fillRule:"evenodd",d:"M10 18a8 8 0 100-16 8 8 0 000 16zm3.857-9.809a.75.75 0 00-1.214-.882l-3.483 4.79-1.88-1.88a.75.75 0 10-1.06 1.061l2.5 2.5a.75.75 0 001.137-.089l4-5.5z",clipRule:"evenodd"})),bo=m.createElement("svg",{xmlns:"http://www.w3.org/2000/svg",viewBox:"0 0 24 24",fill:"currentColor",height:"20",width:"20","aria-hidden":"true"},m.createElement("path",{fillRule:"evenodd",d:"M9.401 3.003c1.155-2 4.043-2 5.197 0l7.355 12.748c1.154 2-.29 4.5-2.599 4.5H4.645c-2.309 0-3.752-2.5-2.598-4.5L9.4 3.003zM12 8.25a.75.75 0 01.75.75v3.75a.75.75 0 01-1.5 0V9a.75.75 0 01.75-.75zm0 8.25a.75.75 0 100-1.5.75.75 0 000 1.5z",clipRule:"evenodd"})),ko=m.createElement("svg",{xmlns:"http://www.w3.org/2000/svg",viewBox:"0 0 20 20",fill:"currentColor",height:"20",width:"20","aria-hidden":"true"},m.createElement("path",{fillRule:"evenodd",d:"M18 10a8 8 0 11-16 0 8 8 0 0116 0zm-7-4a1 1 0 11-2 0 1 1 0 012 0zM9 9a.75.75 0 000 1.5h.253a.25.25 0 01.244.304l-.459 2.066A1.75 1.75 0 0010.747 15H11a.75.75 0 000-1.5h-.253a.25.25 0 01-.244-.304l.459-2.066A1.75 1.75 0 009.253 9H9z",clipRule:"evenodd"})),wo=m.createElement("svg",{xmlns:"http://www.w3.org/2000/svg",viewBox:"0 0 20 20",fill:"currentColor",height:"20",width:"20","aria-hidden":"true"},m.createElement("path",{fillRule:"evenodd",d:"M18 10a8 8 0 11-16 0 8 8 0 0116 0zm-8-5a.75.75 0 01.75.75v4.5a.75.75 0 01-1.5 0v-4.5A.75.75 0 0110 5zm0 10a1 1 0 100-2 1 1 0 000 2z",clipRule:"evenodd"})),xo=m.createElement("svg",{xmlns:"http://www.w3.org/2000/svg",width:"12",height:"12",viewBox:"0 0 24 24",fill:"none",stroke:"currentColor",strokeWidth:"1.5",strokeLinecap:"round",strokeLinejoin:"round","aria-hidden":"true"},m.createElement("line",{x1:"18",y1:"6",x2:"6",y2:"18"}),m.createElement("line",{x1:"6",y1:"6",x2:"18",y2:"18"})),_o=()=>{const[e,t]=m.useState(document.hidden);return m.useEffect(()=>{const n=()=>{t(document.hidden)};return document.addEventListener("visibilitychange",n),()=>document.removeEventListener("visibilitychange",n)},[]),e};let Eo=1;const Mo=100,Vt=e=>{var t;return typeof(e==null?void 0:e.id)=="number"||(e==null||(t=e.id)==null?void 0:t.length)>0?e.id:Eo++};class So{constructor(){this.subscribe=t=>(this.subscribers.push(t),this.getActiveToasts().forEach(n=>t(n)),()=>{const n=this.subscribers.indexOf(t);this.subscribers.splice(n,1)}),this.publish=t=>{this.subscribers.forEach(n=>n(t))},this.addToast=t=>{this.publish(t),this.toasts=[...this.toasts,t],this.trimHistory()},this.trimHistory=()=>{let t=this.toasts.length-Mo;t<=0||(this.toasts=this.toasts.filter(n=>t>0&&this.dismissedToasts.has(n.id)?(this.dismissedToasts.delete(n.id),t--,!1):!0))},this.create=t=>{const{message:n,...o}=t,a=Vt(t),s=this.pendingDismissals.get(a);s!==void 0&&(cancelAnimationFrame(s),this.pendingDismissals.delete(a),this.dismissedToasts.delete(a));const i=this.dismissedToasts.has(a),l=t.dismissible===void 0?!0:t.dismissible;return i&&(this.dismissedToasts.delete(a),this.toasts=this.toasts.filter(d=>d.id!==a)),(i?void 0:this.toasts.find(d=>d.id===a))?this.toasts=this.toasts.map(d=>d.id===a?(this.publish({...d,...t,id:a,title:n}),{...d,...t,id:a,dismissible:l,title:n}):d):this.addToast({title:n,...o,dismissible:l,id:a}),a},this.dismiss=t=>{if(t==null)return this.getActiveToasts().forEach(o=>{this.dismissedToasts.add(o.id),this.subscribers.forEach(a=>a({id:o.id,dismiss:!0}))}),t;this.dismissedToasts.add(t);const n=this.pendingDismissals.get(t);return n!==void 0&&cancelAnimationFrame(n),this.pendingDismissals.set(t,requestAnimationFrame(()=>{this.pendingDismissals.delete(t),this.subscribers.forEach(o=>o({id:t,dismiss:!0}))})),t},this.message=(t,n)=>this.create({...n,message:t,type:void 0}),this.error=(t,n)=>this.create({...n,message:t,type:"error"}),this.success=(t,n)=>this.create({...n,type:"success",message:t}),this.info=(t,n)=>this.create({...n,type:"info",message:t}),this.warning=(t,n)=>this.create({...n,type:"warning",message:t}),this.loading=(t,n)=>this.create({...n,type:"loading",message:t}),this.promise=(t,n)=>{if(!n)return;let o;n.loading!==void 0&&(o=this.create({...n,promise:t,type:"loading",message:n.loading,description:typeof n.description!="function"?n.description:void 0}));const a=Promise.resolve(t instanceof Function?t():t);let s=o!==void 0,i;const l=a.then(async d=>{if(i=["resolve",d],m.isValidElement(d))s=!1,this.create({id:o,type:"default",message:d});else if(No(d)&&!d.ok){s=!1;const r=typeof n.error=="function"?await n.error(`HTTP error! status: ${d.status}`):n.error,f=typeof n.description=="function"?await n.description(`HTTP error! status: ${d.status}`):n.description,g=typeof r=="object"&&!m.isValidElement(r)?r:{message:r};this.create({id:o,type:"error",description:f,...g})}else if(d instanceof Error){s=!1;const r=typeof n.error=="function"?await n.error(d):n.error,f=typeof n.description=="function"?await n.description(d):n.description,g=typeof r=="object"&&!m.isValidElement(r)?r:{message:r};this.create({id:o,type:"error",description:f,...g})}else if(n.success!==void 0){s=!1;const r=typeof n.success=="function"?await n.success(d):n.success,f=typeof n.description=="function"?await n.description(d):n.description,g=typeof r=="object"&&!m.isValidElement(r)?r:{message:r};this.create({id:o,type:"success",description:f,...g})}}).catch(async d=>{if(i=["reject",d],n.error!==void 0){s=!1;const p=typeof n.error=="function"?await n.error(d):n.error,r=typeof n.description=="function"?await n.description(d):n.description,w=typeof p=="object"&&!m.isValidElement(p)?p:{message:p};this.create({id:o,type:"error",description:r,...w})}}).finally(()=>{s&&(this.dismiss(o),o=void 0),n.finally==null||n.finally.call(n)}),h=()=>new Promise((d,p)=>l.then(()=>i[0]==="reject"?p(i[1]):d(i[1])).catch(p));return typeof o!="string"&&typeof o!="number"?{unwrap:h}:Object.assign(o,{unwrap:h})},this.custom=(t,n)=>{const o=Vt(n);return this.create({...n,jsx:t(o),id:o,type:void 0}),o},this.getActiveToasts=()=>this.toasts.filter(t=>!this.dismissedToasts.has(t.id)),this.subscribers=[],this.toasts=[],this.dismissedToasts=new Set,this.pendingDismissals=new Map}}const q=new So,Co=(e,t)=>q.message(e,t),No=e=>e&&typeof e=="object"&&"ok"in e&&typeof e.ok=="boolean"&&"status"in e&&typeof e.status=="number",Do=Co,Ro=()=>q.toasts,Po=()=>q.getActiveToasts(),Ri=Object.assign(Do,{success:q.success,info:q.info,warning:q.warning,error:q.error,custom:q.custom,message:q.message,promise:q.promise,dismiss:q.dismiss,loading:q.loading},{getHistory:Ro,getToasts:Po});po("[data-sonner-toaster][dir=ltr],html[dir=ltr]{--toast-icon-margin-start:-3px;--toast-icon-margin-end:4px;--toast-svg-margin-start:-1px;--toast-svg-margin-end:0px;--toast-button-margin-start:auto;--toast-button-margin-end:0;--toast-close-button-start:0;--toast-close-button-end:unset;--toast-close-button-transform:translate(-35%, -35%)}[data-sonner-toaster][dir=rtl],html[dir=rtl]{--toast-icon-margin-start:4px;--toast-icon-margin-end:-3px;--toast-svg-margin-start:0px;--toast-svg-margin-end:-1px;--toast-button-margin-start:0;--toast-button-margin-end:auto;--toast-close-button-start:unset;--toast-close-button-end:0;--toast-close-button-transform:translate(35%, -35%)}[data-sonner-toaster]{position:fixed;width:var(--width);font-family:ui-sans-serif,system-ui,-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Helvetica Neue,Arial,Noto Sans,sans-serif,Apple Color Emoji,Segoe UI Emoji,Segoe UI Symbol,Noto Color Emoji;--gray1:hsl(0, 0%, 99%);--gray2:hsl(0, 0%, 97.3%);--gray3:hsl(0, 0%, 95.1%);--gray4:hsl(0, 0%, 93%);--gray5:hsl(0, 0%, 90.9%);--gray6:hsl(0, 0%, 88.7%);--gray7:hsl(0, 0%, 85.8%);--gray8:hsl(0, 0%, 78%);--gray9:hsl(0, 0%, 56.1%);--gray10:hsl(0, 0%, 52.3%);--gray11:hsl(0, 0%, 43.5%);--gray12:hsl(0, 0%, 9%);--border-radius:8px;box-sizing:border-box;padding:0;margin:0;list-style:none;outline:0;z-index:999999999;transition:transform .4s ease}@media (hover:none) and (pointer:coarse){[data-sonner-toaster][data-lifted=true]{transform:none}}[data-sonner-toaster][data-x-position=right]{right:var(--offset-right)}[data-sonner-toaster][data-x-position=left]{left:var(--offset-left)}[data-sonner-toaster][data-x-position=center]{left:50%;transform:translateX(-50%)}[data-sonner-toaster][data-y-position=top]{top:var(--offset-top)}[data-sonner-toaster][data-y-position=bottom]{bottom:var(--offset-bottom)}[data-sonner-toast]{--y:translateY(100%);--lift-amount:calc(var(--lift) * var(--gap));z-index:var(--z-index);position:absolute;opacity:0;transform:var(--y);touch-action:none;transition:transform .4s,opacity .4s,height .4s,box-shadow .2s;box-sizing:border-box;outline:0;overflow-wrap:anywhere}[data-sonner-toast][data-styled=true]{padding:16px;background:var(--normal-bg);border:1px solid var(--normal-border);color:var(--normal-text);border-radius:var(--border-radius);box-shadow:0 4px 12px rgba(0,0,0,.1);width:var(--width);font-size:13px;display:flex;align-items:center;gap:6px}[data-sonner-toast]:focus-visible{box-shadow:0 4px 12px rgba(0,0,0,.1),0 0 0 2px rgba(0,0,0,.2)}[data-sonner-toast][data-y-position=top]{top:0;--y:translateY(-100%);--lift:1;--lift-amount:calc(1 * var(--gap))}[data-sonner-toast][data-y-position=bottom]{bottom:0;--y:translateY(100%);--lift:-1;--lift-amount:calc(var(--lift) * var(--gap))}[data-sonner-toast][data-styled=true] [data-description]{font-weight:400;line-height:1.4;color:#3f3f3f}[data-rich-colors=true][data-sonner-toast][data-styled=true] [data-description]{color:inherit}[data-sonner-toaster][data-sonner-theme=dark] [data-description]{color:#e8e8e8}[data-sonner-toast][data-styled=true] [data-title]{font-weight:500;line-height:1.5;color:inherit}[data-sonner-toast][data-styled=true] [data-icon]{display:flex;height:16px;width:16px;position:relative;justify-content:flex-start;align-items:center;flex-shrink:0;margin-left:var(--toast-icon-margin-start);margin-right:var(--toast-icon-margin-end)}[data-sonner-toast][data-promise=true] [data-icon]>svg{opacity:0;transform:scale(.8);transform-origin:center;animation:sonner-fade-in .3s ease forwards}[data-sonner-toast][data-styled=true] [data-icon]>*{flex-shrink:0}[data-sonner-toast][data-styled=true] [data-icon] svg{margin-left:var(--toast-svg-margin-start);margin-right:var(--toast-svg-margin-end)}[data-sonner-toast][data-styled=true] [data-content]{display:flex;flex-direction:column;gap:2px;flex:1;min-width:0}[data-sonner-toast][data-styled=true] [data-button]{border-radius:4px;padding-left:8px;padding-right:8px;height:24px;font-size:12px;color:var(--normal-bg);background:var(--normal-text);margin-left:var(--toast-button-margin-start);margin-right:var(--toast-button-margin-end);border:none;font-weight:500;cursor:pointer;outline:0;display:flex;align-items:center;flex-shrink:0;transition:opacity .4s,box-shadow .2s}[data-sonner-toast][data-styled=true] [data-button]:focus-visible{box-shadow:0 0 0 2px rgba(0,0,0,.4)}[data-sonner-toast][data-styled=true] [data-button]:first-of-type{margin-left:var(--toast-button-margin-start);margin-right:var(--toast-button-margin-end)}[data-sonner-toast][data-styled=true] [data-cancel]{color:var(--normal-text);background:rgba(0,0,0,.08)}[data-sonner-toaster][data-sonner-theme=dark] [data-sonner-toast][data-styled=true] [data-cancel]{background:rgba(255,255,255,.3)}[data-sonner-toast][data-styled=true] [data-close-button]{position:absolute;left:var(--toast-close-button-start);right:var(--toast-close-button-end);top:0;height:20px;width:20px;display:flex;justify-content:center;align-items:center;padding:0;color:var(--normal-text);background:var(--normal-bg);border:1px solid var(--normal-border);transform:var(--toast-close-button-transform);border-radius:50%;cursor:pointer;z-index:1;transition:opacity .1s,background .2s,border-color .2s}[data-sonner-toast][data-styled=true] [data-close-button]:focus-visible{box-shadow:0 4px 12px rgba(0,0,0,.1),0 0 0 2px rgba(0,0,0,.2)}[data-sonner-toast][data-styled=true] [data-disabled=true]{cursor:not-allowed}[data-sonner-toast][data-styled=true]:hover [data-close-button]:hover{background:var(--gray2);border-color:var(--gray5)}[data-sonner-toast][data-swiping=true]::before{content:'';position:absolute;left:-100%;right:-100%;height:100%;z-index:-1}[data-sonner-toast][data-y-position=top][data-swiping=true]::before{bottom:50%;transform:scaleY(3) translateY(50%)}[data-sonner-toast][data-y-position=bottom][data-swiping=true]::before{top:50%;transform:scaleY(3) translateY(-50%)}[data-sonner-toast][data-swiping=false][data-removed=true]::before{content:'';position:absolute;inset:0;transform:scaleY(2)}[data-sonner-toast][data-expanded=true]::after{content:'';position:absolute;left:0;height:calc(var(--gap) + 1px);bottom:100%;width:100%}[data-sonner-toast][data-mounted=true]{--y:translateY(0);opacity:1}[data-sonner-toast][data-expanded=false][data-front=false]{--scale:var(--toasts-before) * 0.05 + 1;--y:translateY(calc(var(--lift-amount) * var(--toasts-before))) scale(calc(-1 * var(--scale)));height:var(--front-toast-height)}[data-sonner-toast]>*{transition:opacity .4s}[data-sonner-toast][data-x-position=right]{right:0}[data-sonner-toast][data-x-position=left]{left:0}[data-sonner-toast][data-expanded=false][data-front=false][data-styled=true]>*{opacity:0}[data-sonner-toast][data-visible=false]{opacity:0;pointer-events:none}[data-sonner-toast][data-mounted=true][data-expanded=true]{--y:translateY(calc(var(--lift) * var(--offset)));height:var(--initial-height)}[data-sonner-toast][data-removed=true][data-front=true][data-swipe-out=false]{--y:translateY(calc(var(--lift) * -100%));opacity:0}[data-sonner-toast][data-removed=true][data-front=false][data-swipe-out=false][data-expanded=true]{--y:translateY(calc(var(--lift) * var(--offset) + var(--lift) * -100%));opacity:0}[data-sonner-toast][data-removed=true][data-front=false][data-swipe-out=false][data-expanded=false]{--y:translateY(40%);opacity:0;transition:transform .5s,opacity .2s}[data-sonner-toast][data-removed=true][data-front=false]::before{height:calc(var(--initial-height) + 20%)}[data-sonner-toast][data-swiping=true]{transform:var(--y) translateY(var(--swipe-amount-y,0)) translateX(var(--swipe-amount-x,0));transition:none}[data-sonner-toast][data-swiped=true]{-webkit-user-select:none;user-select:none}[data-sonner-toast][data-swipe-out=true][data-y-position=bottom],[data-sonner-toast][data-swipe-out=true][data-y-position=top]{animation-duration:.2s;animation-timing-function:ease-out;animation-fill-mode:forwards}[data-sonner-toast][data-swipe-out=true][data-swipe-direction=left]{animation-name:swipe-out-left}[data-sonner-toast][data-swipe-out=true][data-swipe-direction=right]{animation-name:swipe-out-right}[data-sonner-toast][data-swipe-out=true][data-swipe-direction=up]{animation-name:swipe-out-up}[data-sonner-toast][data-swipe-out=true][data-swipe-direction=down]{animation-name:swipe-out-down}@keyframes swipe-out-left{from{transform:var(--y) translateX(var(--swipe-amount-x));opacity:1}to{transform:var(--y) translateX(calc(var(--swipe-amount-x) - 100%));opacity:0}}@keyframes swipe-out-right{from{transform:var(--y) translateX(var(--swipe-amount-x));opacity:1}to{transform:var(--y) translateX(calc(var(--swipe-amount-x) + 100%));opacity:0}}@keyframes swipe-out-up{from{transform:var(--y) translateY(var(--swipe-amount-y));opacity:1}to{transform:var(--y) translateY(calc(var(--swipe-amount-y) - 100%));opacity:0}}@keyframes swipe-out-down{from{transform:var(--y) translateY(var(--swipe-amount-y));opacity:1}to{transform:var(--y) translateY(calc(var(--swipe-amount-y) + 100%));opacity:0}}@media (max-width:600px){[data-sonner-toaster]{position:fixed;right:var(--mobile-offset-right);left:var(--mobile-offset-left);width:100%}[data-sonner-toaster][dir=rtl]{left:calc(var(--mobile-offset-left) * -1)}[data-sonner-toaster] [data-sonner-toast]{left:0;right:0;width:calc(100% - var(--mobile-offset-left) * 2)}[data-sonner-toaster][data-x-position=left]{left:var(--mobile-offset-left)}[data-sonner-toaster][data-y-position=bottom]{bottom:var(--mobile-offset-bottom)}[data-sonner-toaster][data-y-position=top]{top:var(--mobile-offset-top)}[data-sonner-toaster][data-x-position=center]{left:var(--mobile-offset-left);right:var(--mobile-offset-right);transform:none}}[data-sonner-toaster][data-sonner-theme=light]{--normal-bg:#fff;--normal-border:var(--gray4);--normal-text:var(--gray12);--success-bg:hsl(143, 85%, 96%);--success-border:hsl(145, 92%, 87%);--success-text:hsl(140, 100%, 27%);--info-bg:hsl(208, 100%, 97%);--info-border:hsl(221, 91%, 93%);--info-text:hsl(210, 92%, 45%);--warning-bg:hsl(49, 100%, 97%);--warning-border:hsl(49, 91%, 84%);--warning-text:hsl(31, 92%, 45%);--error-bg:hsl(359, 100%, 97%);--error-border:hsl(359, 100%, 94%);--error-text:hsl(360, 100%, 45%)}[data-sonner-toaster][data-sonner-theme=light] [data-sonner-toast][data-invert=true]{--normal-bg:#000;--normal-border:hsl(0, 0%, 20%);--normal-text:var(--gray1)}[data-sonner-toaster][data-sonner-theme=dark] [data-sonner-toast][data-invert=true]{--normal-bg:#fff;--normal-border:var(--gray3);--normal-text:var(--gray12)}[data-sonner-toaster][data-sonner-theme=dark]{--normal-bg:#000;--normal-bg-hover:hsl(0, 0%, 12%);--normal-border:hsl(0, 0%, 20%);--normal-border-hover:hsl(0, 0%, 25%);--normal-text:var(--gray1);--success-bg:hsl(150, 100%, 6%);--success-border:hsl(147, 100%, 12%);--success-text:hsl(150, 86%, 65%);--info-bg:hsl(215, 100%, 6%);--info-border:hsl(223, 43%, 17%);--info-text:hsl(216, 87%, 65%);--warning-bg:hsl(64, 100%, 6%);--warning-border:hsl(60, 100%, 9%);--warning-text:hsl(46, 87%, 65%);--error-bg:hsl(358, 76%, 10%);--error-border:hsl(357, 89%, 16%);--error-text:hsl(358, 100%, 81%)}[data-sonner-toaster][data-sonner-theme=dark] [data-sonner-toast] [data-close-button]{background:var(--normal-bg);border-color:var(--normal-border);color:var(--normal-text)}[data-sonner-toaster][data-sonner-theme=dark] [data-sonner-toast] [data-close-button]:hover{background:var(--normal-bg-hover);border-color:var(--normal-border-hover)}[data-rich-colors=true][data-sonner-toast][data-type=success]{background:var(--success-bg);border-color:var(--success-border);color:var(--success-text)}[data-rich-colors=true][data-sonner-toast][data-type=success] [data-close-button]{background:var(--success-bg);border-color:var(--success-border);color:var(--success-text)}[data-rich-colors=true][data-sonner-toast][data-type=info]{background:var(--info-bg);border-color:var(--info-border);color:var(--info-text)}[data-rich-colors=true][data-sonner-toast][data-type=info] [data-close-button]{background:var(--info-bg);border-color:var(--info-border);color:var(--info-text)}[data-rich-colors=true][data-sonner-toast][data-type=warning]{background:var(--warning-bg);border-color:var(--warning-border);color:var(--warning-text)}[data-rich-colors=true][data-sonner-toast][data-type=warning] [data-close-button]{background:var(--warning-bg);border-color:var(--warning-border);color:var(--warning-text)}[data-rich-colors=true][data-sonner-toast][data-type=error]{background:var(--error-bg);border-color:var(--error-border);color:var(--error-text)}[data-rich-colors=true][data-sonner-toast][data-type=error] [data-close-button]{background:var(--error-bg);border-color:var(--error-border);color:var(--error-text)}.sonner-loading-wrapper{--size:16px;height:var(--size);width:var(--size);position:absolute;inset:0;z-index:10}.sonner-loading-wrapper[data-visible=false]{transform-origin:center;animation:sonner-fade-out .2s ease forwards}.sonner-spinner{position:relative;top:50%;left:50%;height:var(--size);width:var(--size)}.sonner-loading-bar{animation:sonner-spin 1.2s linear infinite;background:var(--gray11);border-radius:6px;height:8%;left:-10%;position:absolute;top:-3.9%;width:24%}.sonner-loading-bar:first-child{animation-delay:-1.2s;transform:rotate(.0001deg) translate(146%)}.sonner-loading-bar:nth-child(2){animation-delay:-1.1s;transform:rotate(30deg) translate(146%)}.sonner-loading-bar:nth-child(3){animation-delay:-1s;transform:rotate(60deg) translate(146%)}.sonner-loading-bar:nth-child(4){animation-delay:-.9s;transform:rotate(90deg) translate(146%)}.sonner-loading-bar:nth-child(5){animation-delay:-.8s;transform:rotate(120deg) translate(146%)}.sonner-loading-bar:nth-child(6){animation-delay:-.7s;transform:rotate(150deg) translate(146%)}.sonner-loading-bar:nth-child(7){animation-delay:-.6s;transform:rotate(180deg) translate(146%)}.sonner-loading-bar:nth-child(8){animation-delay:-.5s;transform:rotate(210deg) translate(146%)}.sonner-loading-bar:nth-child(9){animation-delay:-.4s;transform:rotate(240deg) translate(146%)}.sonner-loading-bar:nth-child(10){animation-delay:-.3s;transform:rotate(270deg) translate(146%)}.sonner-loading-bar:nth-child(11){animation-delay:-.2s;transform:rotate(300deg) translate(146%)}.sonner-loading-bar:nth-child(12){animation-delay:-.1s;transform:rotate(330deg) translate(146%)}@keyframes sonner-fade-in{0%{opacity:0;transform:scale(.8)}100%{opacity:1;transform:scale(1)}}@keyframes sonner-fade-out{0%{opacity:1;transform:scale(1)}100%{opacity:0;transform:scale(.8)}}@keyframes sonner-spin{0%{opacity:1}100%{opacity:.15}}@media (prefers-reduced-motion){.sonner-loading-bar,[data-sonner-toast],[data-sonner-toast]>*{transition:none!important;animation:none!important}}.sonner-loader{position:absolute;top:50%;left:50%;transform:translate(-50%,-50%);transform-origin:center;transition:opacity .2s,transform .2s}.sonner-loader[data-visible=false]{opacity:0;transform:scale(.8) translate(-50%,-50%)}");function qe(e){return e.label!==void 0}const To=3,Ao="24px",Oo="16px",Ht=4e3,$o=356,Io=14,Lo=45,jo=200;function oe(...e){return e.filter(Boolean).join(" ")}function Fo(e){const[t,n]=e.split("-"),o=[];return t&&o.push(t),n&&o.push(n),o}const zo=e=>{var t,n,o,a,s,i,l,h,d;const{invert:p,toast:r,unstyled:f,interacting:w,setHeights:g,visibleToasts:v,heights:k,index:y,toasts:S,expanded:b,removeToast:E,defaultRichColors:_,closeButton:N,style:M,cancelButtonStyle:O,actionButtonStyle:F,className:pe="",descriptionClassName:U="",duration:D,position:ie,gap:X,expandByDefault:be,classNames:P,icons:J,closeButtonAriaLabel:ce="Close toast"}=e,[W,Oe]=m.useState(null),[le,me]=m.useState(null),[we,C]=m.useState(!1),[A,$]=m.useState(!1),[K,ye]=m.useState(!1),[T,$e]=m.useState(!1),[Ve,Ie]=m.useState(!1),[Le,nt]=m.useState(0),[no,Tt]=m.useState(0),je=m.useRef(r.duration||D||Ht),At=m.useRef(null),de=m.useRef(null),oo=y===0,ro=y+1<=v,V=r.type,Ot=V??"default",xe=r.dismissible!==!1,ao=r.className||"",so=r.descriptionClassName||"",He=m.useMemo(()=>k.findIndex(x=>x.toastId===r.id)||0,[k,r.id]),io=m.useMemo(()=>{var x;return(x=r.closeButton)!=null?x:N},[r.closeButton,N]),$t=m.useMemo(()=>r.duration||D||Ht,[r.duration,D]),ot=m.useRef(0),_e=m.useRef(0),It=m.useRef(0),Ee=m.useRef(null),[co,lo]=ie.split("-"),Lt=m.useMemo(()=>k.reduce((x,L,B)=>B>=He?x:x+L.height,0),[k,He]),jt=_o(),ee=m.useMemo(()=>{var x;return(x=e.swipeDirections)!=null?x:Fo(ie)},[e.swipeDirections,ie]),uo=r.invert||p,rt=V==="loading";_e.current=m.useMemo(()=>He*X+Lt,[He,Lt]),m.useEffect(()=>{je.current=$t},[$t]),m.useEffect(()=>{C(!0)},[]),m.useEffect(()=>{const x=de.current;if(x){const L=x.getBoundingClientRect().height;return Tt(L),g(B=>[{toastId:r.id,height:L,position:r.position},...B]),()=>g(B=>B.filter(H=>H.toastId!==r.id))}},[g,r.id]),m.useLayoutEffect(()=>{if(!we)return;const x=de.current,L=x.style.height;x.style.height="auto";const B=x.getBoundingClientRect().height;x.style.height=L,Tt(B),g(H=>H.find(z=>z.toastId===r.id)?H.map(z=>z.toastId===r.id?{...z,height:B}:z):[{toastId:r.id,height:B,position:r.position},...H])},[we,r.title,r.description,g,r.id,r.jsx,r.action,r.cancel]);const ve=m.useCallback(()=>{$(!0),nt(_e.current),g(x=>x.filter(L=>L.toastId!==r.id)),setTimeout(()=>{E(r)},jo)},[r,E,g,_e]);m.useEffect(()=>{if(r.promise&&V==="loading"||r.duration===1/0||r.type==="loading")return;let x;return b||w||jt?(()=>{if(It.current<ot.current){const H=new Date().getTime()-ot.current;je.current=je.current-H}It.current=new Date().getTime()})():(()=>{je.current!==1/0&&(ot.current=new Date().getTime(),x=setTimeout(()=>{r.onAutoClose==null||r.onAutoClose.call(r,r),ve()},je.current))})(),()=>clearTimeout(x)},[b,w,r,V,jt,ve]),m.useEffect(()=>{r.delete&&(ve(),r.onDismiss==null||r.onDismiss.call(r,r))},[ve,r.delete]);function Ft(){var x;if(J!=null&&J.loading){var L;return m.createElement("div",{className:oe(P==null?void 0:P.loader,r==null||(L=r.classNames)==null?void 0:L.loader,"sonner-loader"),"data-visible":V==="loading"},J.loading)}return m.createElement(vo,{className:oe(P==null?void 0:P.loader,r==null||(x=r.classNames)==null?void 0:x.loader),visible:V==="loading"})}const fo=r.icon||(J==null?void 0:J[V])||mo(V);var zt,Bt;return m.createElement("li",{tabIndex:0,ref:de,className:oe(pe,ao,P==null?void 0:P.toast,r==null||(t=r.classNames)==null?void 0:t.toast,P==null?void 0:P[Ot],r==null||(n=r.classNames)==null?void 0:n[Ot]),"data-sonner-toast":"","data-rich-colors":(zt=r.richColors)!=null?zt:_,"data-styled":!(r.jsx||r.unstyled||f),"data-mounted":we,"data-promise":!!r.promise,"data-swiped":Ve,"data-removed":A,"data-visible":ro,"data-y-position":co,"data-x-position":lo,"data-index":y,"data-front":oo,"data-swiping":K,"data-dismissible":xe,"data-type":V,"data-invert":uo,"data-swipe-out":T,"data-swipe-direction":le,"data-expanded":!!(b||be&&we),"data-testid":r.testId,style:{"--index":y,"--toasts-before":y,"--z-index":S.length-y,"--offset":`${A?Le:_e.current}px`,"--initial-height":be?"auto":`${no}px`,...M,...r.style},onDragEnd:()=>{ye(!1),Oe(null),Ee.current=null},onPointerDown:x=>{x.button!==2&&(rt||!xe||(At.current=new Date,nt(_e.current),x.target.setPointerCapture(x.pointerId),x.target.tagName!=="BUTTON"&&(ye(!0),Ee.current={x:x.clientX,y:x.clientY})))},onPointerUp:()=>{var x,L,B;if(T||!xe)return;Ee.current=null;const H=Number(((x=de.current)==null?void 0:x.style.getPropertyValue("--swipe-amount-x").replace("px",""))||0),Fe=Number(((L=de.current)==null?void 0:L.style.getPropertyValue("--swipe-amount-y").replace("px",""))||0),z=new Date().getTime()-((B=At.current)==null?void 0:B.getTime()),G=W==="x"?H:Fe,te=Math.abs(G)/z;if((W==="x"?ee.includes(H>0?"right":"left"):ee.includes(Fe>0?"bottom":"top"))&&(Math.abs(G)>=Lo||te>.11)){nt(_e.current),r.onDismiss==null||r.onDismiss.call(r,r),me(W==="x"?H>0?"right":"left":Fe>0?"down":"up"),ve(),$e(!0);return}else{var ne,st;(ne=de.current)==null||ne.style.setProperty("--swipe-amount-x","0px"),(st=de.current)==null||st.style.setProperty("--swipe-amount-y","0px")}Ie(!1),ye(!1),Oe(null)},onPointerMove:x=>{var L,B,H;if(!Ee.current||!xe||((L=window.getSelection())==null?void 0:L.toString().length)>0)return;const z=x.clientY-Ee.current.y,G=x.clientX-Ee.current.x;!W&&(Math.abs(G)>1||Math.abs(z)>1)&&Oe(Math.abs(G)>Math.abs(z)?"x":"y");let te={x:0,y:0};const at=ne=>1/(1.5+Math.abs(ne)/20);if(W==="y"){if(ee.includes("top")||ee.includes("bottom"))if(ee.includes("top")&&z<0||ee.includes("bottom")&&z>0)te.y=z;else{const ne=z*at(z);te.y=Math.abs(ne)<Math.abs(z)?ne:z}}else if(W==="x"&&(ee.includes("left")||ee.includes("right")))if(ee.includes("left")&&G<0||ee.includes("right")&&G>0)te.x=G;else{const ne=G*at(G);te.x=Math.abs(ne)<Math.abs(G)?ne:G}(Math.abs(te.x)>0||Math.abs(te.y)>0)&&Ie(!0),(B=de.current)==null||B.style.setProperty("--swipe-amount-x",`${te.x}px`),(H=de.current)==null||H.style.setProperty("--swipe-amount-y",`${te.y}px`)}},io&&!r.jsx&&V!=="loading"?m.createElement("button",{"aria-label":ce,"data-disabled":rt,"data-close-button":!0,onClick:rt||!xe?()=>{}:()=>{ve(),r.onDismiss==null||r.onDismiss.call(r,r)},className:oe(P==null?void 0:P.closeButton,r==null||(o=r.classNames)==null?void 0:o.closeButton)},(Bt=J==null?void 0:J.close)!=null?Bt:xo):null,(V||r.icon||r.promise)&&r.icon!==null&&((J==null?void 0:J[V])!==null||r.icon)?m.createElement("div",{"data-icon":"",className:oe(P==null?void 0:P.icon,r==null||(a=r.classNames)==null?void 0:a.icon)},V==="loading"?r.icon||Ft():r.promise?Ft():null,V!=="loading"?fo:null):null,m.createElement("div",{"data-content":"",className:oe(P==null?void 0:P.content,r==null||(s=r.classNames)==null?void 0:s.content)},m.createElement("div",{"data-title":"",className:oe(P==null?void 0:P.title,r==null||(i=r.classNames)==null?void 0:i.title)},r.jsx?r.jsx:typeof r.title=="function"?r.title():r.title),r.description?m.createElement("div",{"data-description":"",className:oe(U,so,P==null?void 0:P.description,r==null||(l=r.classNames)==null?void 0:l.description)},typeof r.description=="function"?r.description():r.description):null),m.isValidElement(r.cancel)?r.cancel:r.cancel&&qe(r.cancel)?m.createElement("button",{"data-button":!0,"data-cancel":!0,style:r.cancelButtonStyle||O,onClick:x=>{qe(r.cancel)&&xe&&(r.cancel.onClick==null||r.cancel.onClick.call(r.cancel,x),ve())},className:oe(P==null?void 0:P.cancelButton,r==null||(h=r.classNames)==null?void 0:h.cancelButton)},r.cancel.label):null,m.isValidElement(r.action)?r.action:r.action&&qe(r.action)?m.createElement("button",{"data-button":!0,"data-action":!0,style:r.actionButtonStyle||F,onClick:x=>{qe(r.action)&&(r.action.onClick==null||r.action.onClick.call(r.action,x),!x.defaultPrevented&&ve())},className:oe(P==null?void 0:P.actionButton,r==null||(d=r.classNames)==null?void 0:d.actionButton)},r.action.label):null)};function qt(){if(typeof window>"u"||typeof document>"u")return"ltr";const e=document.documentElement.getAttribute("dir");return e==="auto"||!e?window.getComputedStyle(document.documentElement).direction:e}function Bo(e,t){const n={};return[e,t].forEach((o,a)=>{const s=a===1,i=s?"--mobile-offset":"--offset",l=s?Oo:Ao;function h(d){["top","right","bottom","left"].forEach(p=>{n[`${i}-${p}`]=typeof d=="number"?`${d}px`:d})}typeof o=="number"||typeof o=="string"?h(o):typeof o=="object"?["top","right","bottom","left"].forEach(d=>{o[d]===void 0?n[`${i}-${d}`]=l:n[`${i}-${d}`]=typeof o[d]=="number"?`${o[d]}px`:o[d]}):h(l)}),n}const Pi=m.forwardRef(function(t,n){const{id:o,invert:a,position:s="bottom-right",hotkey:i=["altKey","KeyT"],expand:l,closeButton:h,className:d,offset:p,mobileOffset:r,theme:f="light",richColors:w,duration:g,style:v,visibleToasts:k=To,toastOptions:y,dir:S=qt(),gap:b=Io,icons:E,customAriaLabel:_,containerAriaLabel:N="Notifications"}=t,[M,O]=m.useState([]),F=m.useMemo(()=>o?M.filter(C=>C.toasterId===o):M.filter(C=>!C.toasterId),[M,o]),pe=m.useMemo(()=>Array.from(new Set([s].concat(F.filter(C=>C.position).map(C=>C.position)))),[F,s]),[U,D]=m.useState([]),[ie,X]=m.useState(!1),[be,P]=m.useState(!1),[J,ce]=m.useState(f!=="system"?f:typeof window<"u"&&window.matchMedia&&window.matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light"),W=m.useRef(null),Oe=i.join("+").replace(/Key/g,"").replace(/Digit/g,""),le=m.useRef(null),me=m.useRef(!1),we=m.useCallback(C=>{O(A=>{var $;return($=A.find(K=>K.id===C.id))!=null&&$.delete||q.dismiss(C.id),A.filter(({id:K})=>K!==C.id)})},[]);return m.useEffect(()=>q.subscribe(C=>{if(C.dismiss){requestAnimationFrame(()=>{O(A=>A.map($=>$.id===C.id?{...$,delete:!0}:$))});return}setTimeout(()=>{ho.flushSync(()=>{O(A=>{const $=A.findIndex(K=>K.id===C.id);return $!==-1?[...A.slice(0,$),{...A[$],...C},...A.slice($+1)]:[C,...A]})})})}),[]),m.useEffect(()=>{if(f!=="system"){ce(f);return}if(f==="system"&&(window.matchMedia&&window.matchMedia("(prefers-color-scheme: dark)").matches?ce("dark"):ce("light")),typeof window>"u")return;const C=window.matchMedia("(prefers-color-scheme: dark)");try{C.addEventListener("change",({matches:A})=>{ce(A?"dark":"light")})}catch{C.addListener(({matches:$})=>{try{ce($?"dark":"light")}catch(K){console.error(K)}})}},[f]),m.useEffect(()=>{M.length<=1&&X(!1)},[M]),m.useEffect(()=>{const C=A=>{var $;if(i.length>0&&i.every(T=>A[T]||A.code===T)){var ye;X(!0),(ye=W.current)==null||ye.focus()}A.code==="Escape"&&(document.activeElement===W.current||($=W.current)!=null&&$.contains(document.activeElement))&&X(!1)};return document.addEventListener("keydown",C),()=>document.removeEventListener("keydown",C)},[i]),m.useEffect(()=>{if(W.current)return()=>{le.current&&(le.current.focus({preventScroll:!0}),le.current=null,me.current=!1)}},[W.current]),m.createElement("section",{ref:n,"aria-label":_??`${N} ${Oe}`,tabIndex:-1,"aria-live":"polite","aria-relevant":"additions text","aria-atomic":"false",suppressHydrationWarning:!0,"data-react-aria-top-layer":!0},pe.map((C,A)=>{var $;const[K,ye]=C.split("-");return F.length?m.createElement("ol",{key:C,dir:S==="auto"?qt():S,tabIndex:-1,ref:W,className:d,"data-sonner-toaster":!0,"data-sonner-theme":J,"data-y-position":K,"data-x-position":ye,style:{"--front-toast-height":`${(($=U[0])==null?void 0:$.height)||0}px`,"--width":`${$o}px`,"--gap":`${b}px`,...v,...Bo(p,r)},onBlur:T=>{me.current&&!T.currentTarget.contains(T.relatedTarget)&&(me.current=!1,le.current&&(le.current.focus({preventScroll:!0}),le.current=null))},onFocus:T=>{T.target instanceof HTMLElement&&T.target.dataset.dismissible==="false"||me.current||(me.current=!0,le.current=T.relatedTarget)},onMouseEnter:()=>X(!0),onMouseMove:()=>X(!0),onMouseLeave:()=>{be||X(!1)},onDragEnd:()=>X(!1),onPointerDown:T=>{T.target instanceof HTMLElement&&T.target.dataset.dismissible==="false"||P(!0)},onPointerUp:()=>P(!1)},F.filter(T=>!T.position&&A===0||T.position===C).map((T,$e)=>{var Ve,Ie;return m.createElement(zo,{key:T.id,icons:E,index:$e,toast:T,defaultRichColors:w,duration:(Ve=y==null?void 0:y.duration)!=null?Ve:g,className:y==null?void 0:y.className,descriptionClassName:y==null?void 0:y.descriptionClassName,invert:a,visibleToasts:k,closeButton:(Ie=y==null?void 0:y.closeButton)!=null?Ie:h,interacting:be,position:C,style:y==null?void 0:y.style,unstyled:y==null?void 0:y.unstyled,classNames:y==null?void 0:y.classNames,cancelButtonStyle:y==null?void 0:y.cancelButtonStyle,actionButtonStyle:y==null?void 0:y.actionButtonStyle,closeButtonAriaLabel:y==null?void 0:y.closeButtonAriaLabel,removeToast:we,toasts:F.filter(Le=>Le.position==T.position),heights:U.filter(Le=>Le.position==T.position),setHeights:D,expandByDefault:l,gap:b,expanded:ie,swipeDirections:t.swipeDirections})})):null}))});/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Vo=e=>e.replace(/([a-z0-9])([A-Z])/g,"$1-$2").toLowerCase(),Ho=e=>e.replace(/^([A-Z])|[\s-_]+(\w)/g,(t,n,o)=>o?o.toUpperCase():n.toLowerCase()),Ut=e=>{const t=Ho(e);return t.charAt(0).toUpperCase()+t.slice(1)},an=(...e)=>e.filter((t,n,o)=>!!t&&t.trim()!==""&&o.indexOf(t)===n).join(" ").trim(),qo=e=>{for(const t in e)if(t.startsWith("aria-")||t==="role"||t==="title")return!0};/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */var Uo={xmlns:"http://www.w3.org/2000/svg",width:24,height:24,viewBox:"0 0 24 24",fill:"none",stroke:"currentColor",strokeWidth:2,strokeLinecap:"round",strokeLinejoin:"round"};/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Wo=c.forwardRef(({color:e="currentColor",size:t=24,strokeWidth:n=2,absoluteStrokeWidth:o,className:a="",children:s,iconNode:i,...l},h)=>c.createElement("svg",{ref:h,...Uo,width:t,height:t,stroke:e,strokeWidth:o?Number(n)*24/Number(t):n,className:an("lucide",a),...!s&&!qo(l)&&{"aria-hidden":"true"},...l},[...i.map(([d,p])=>c.createElement(d,p)),...Array.isArray(s)?s:[s]]));/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const u=(e,t)=>{const n=c.forwardRef(({className:o,...a},s)=>c.createElement(Wo,{ref:s,iconNode:t,className:an(`lucide-${Vo(Ut(e))}`,`lucide-${e}`,o),...a}));return n.displayName=Ut(e),n};/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Yo=[["path",{d:"M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2",key:"169zse"}]],Ti=u("activity",Yo);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Zo=[["path",{d:"M12 22V8",key:"qkxhtm"}],["path",{d:"M5 12H2a10 10 0 0 0 20 0h-3",key:"1hv3nh"}],["circle",{cx:"12",cy:"5",r:"3",key:"rqqgnr"}]],Ai=u("anchor",Zo);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Xo=[["rect",{width:"20",height:"5",x:"2",y:"3",rx:"1",key:"1wp1u1"}],["path",{d:"M4 8v11a2 2 0 0 0 2 2h2",key:"tvwodi"}],["path",{d:"M20 8v11a2 2 0 0 1-2 2h-2",key:"1gkqxj"}],["path",{d:"m9 15 3-3 3 3",key:"1pd0qc"}],["path",{d:"M12 12v9",key:"192myk"}]],Oi=u("archive-restore",Xo);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Ko=[["path",{d:"M12 5v14",key:"s699le"}],["path",{d:"m19 12-7 7-7-7",key:"1idqje"}]],$i=u("arrow-down",Ko);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Go=[["path",{d:"m12 19-7-7 7-7",key:"1l729n"}],["path",{d:"M19 12H5",key:"x3x0zl"}]],Ii=u("arrow-left",Go);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Qo=[["path",{d:"m16 3 4 4-4 4",key:"1x1c3m"}],["path",{d:"M20 7H4",key:"zbl0bi"}],["path",{d:"m8 21-4-4 4-4",key:"h9nckh"}],["path",{d:"M4 17h16",key:"g4d7ey"}]],Li=u("arrow-right-left",Qo);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Jo=[["path",{d:"M5 12h14",key:"1ays0h"}],["path",{d:"m12 5 7 7-7 7",key:"xquz4c"}]],ji=u("arrow-right",Jo);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const er=[["path",{d:"m21 16-4 4-4-4",key:"f6ql7i"}],["path",{d:"M17 20V4",key:"1ejh1v"}],["path",{d:"m3 8 4-4 4 4",key:"11wl7u"}],["path",{d:"M7 4v16",key:"1glfcx"}]],Fi=u("arrow-up-down",er);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const tr=[["path",{d:"m5 12 7-7 7 7",key:"hav0vg"}],["path",{d:"M12 19V5",key:"x0mq9r"}]],zi=u("arrow-up",tr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const nr=[["circle",{cx:"12",cy:"12",r:"10",key:"1mglay"}],["path",{d:"m4.9 4.9 14.2 14.2",key:"1m5liu"}]],Bi=u("ban",nr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const or=[["path",{d:"M10.268 21a2 2 0 0 0 3.464 0",key:"vwvbt9"}],["path",{d:"M22 8c0-2.3-.8-4.3-2-6",key:"5bb3ad"}],["path",{d:"M3.262 15.326A1 1 0 0 0 4 17h16a1 1 0 0 0 .74-1.673C19.41 13.956 18 12.499 18 8A6 6 0 0 0 6 8c0 4.499-1.411 5.956-2.738 7.326",key:"11g9vi"}],["path",{d:"M4 2C2.8 3.7 2 5.7 2 8",key:"tap9e0"}]],Vi=u("bell-ring",or);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const rr=[["path",{d:"M12 7v14",key:"1akyts"}],["path",{d:"M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z",key:"ruj8y"}]],Hi=u("book-open",rr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const ar=[["path",{d:"m19 21-7-4-7 4V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2Z",key:"169p4p"}],["path",{d:"m9 10 2 2 4-4",key:"1gnqz4"}]],qi=u("bookmark-check",ar);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const sr=[["path",{d:"M8 2v4",key:"1cmpym"}],["path",{d:"M16 2v4",key:"4m81vk"}],["rect",{width:"18",height:"18",x:"3",y:"4",rx:"2",key:"1hopcy"}],["path",{d:"M3 10h18",key:"8toen8"}]],Ui=u("calendar",sr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const ir=[["rect",{width:"18",height:"14",x:"3",y:"5",rx:"2",ry:"2",key:"12ruh7"}],["path",{d:"M7 15h4M15 15h2M7 11h2M13 11h4",key:"1ueiar"}]],Wi=u("captions",ir);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const cr=[["path",{d:"M3 3v16a2 2 0 0 0 2 2h16",key:"c24i48"}],["path",{d:"M18 17V9",key:"2bz60n"}],["path",{d:"M13 17V5",key:"1frdt8"}],["path",{d:"M8 17v-3",key:"17ska0"}]],Yi=u("chart-column",cr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const lr=[["path",{d:"M20 6 9 17l-5-5",key:"1gmf2c"}]],Zi=u("check",lr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const dr=[["path",{d:"m6 9 6 6 6-6",key:"qrunsl"}]],Xi=u("chevron-down",dr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const ur=[["path",{d:"m15 18-6-6 6-6",key:"1wnfg3"}]],Ki=u("chevron-left",ur);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const fr=[["path",{d:"m9 18 6-6-6-6",key:"mthhwq"}]],Gi=u("chevron-right",fr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const hr=[["path",{d:"m18 15-6-6-6 6",key:"153udz"}]],Qi=u("chevron-up",hr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const pr=[["circle",{cx:"12",cy:"12",r:"10",key:"1mglay"}],["line",{x1:"12",x2:"12",y1:"8",y2:"12",key:"1pkeuh"}],["line",{x1:"12",x2:"12.01",y1:"16",y2:"16",key:"4dfq90"}]],Ji=u("circle-alert",pr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const mr=[["circle",{cx:"12",cy:"12",r:"10",key:"1mglay"}],["path",{d:"m16 12-4-4-4 4",key:"177agl"}],["path",{d:"M12 16V8",key:"1sbj14"}]],ec=u("circle-arrow-up",mr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const yr=[["circle",{cx:"12",cy:"12",r:"10",key:"1mglay"}],["path",{d:"m9 12 2 2 4-4",key:"dzmm74"}]],tc=u("circle-check",yr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const vr=[["circle",{cx:"12",cy:"12",r:"10",key:"1mglay"}],["polygon",{points:"10 8 16 12 10 16 10 8",key:"1cimsy"}]],nc=u("circle-play",vr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const gr=[["circle",{cx:"12",cy:"12",r:"10",key:"1mglay"}],["rect",{x:"9",y:"9",width:"6",height:"6",rx:"1",key:"1ssd4o"}]],oc=u("circle-stop",gr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const br=[["circle",{cx:"12",cy:"12",r:"10",key:"1mglay"}],["path",{d:"m15 9-6 6",key:"1uzhvr"}],["path",{d:"m9 9 6 6",key:"z0biqf"}]],rc=u("circle-x",br);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const kr=[["circle",{cx:"12",cy:"12",r:"10",key:"1mglay"}],["polyline",{points:"12 6 12 12 16 14",key:"68esgv"}]],ac=u("clock",kr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const wr=[["circle",{cx:"8",cy:"8",r:"6",key:"3yglwk"}],["path",{d:"M18.09 10.37A6 6 0 1 1 10.34 18",key:"t5s6rm"}],["path",{d:"M7 6h1v4",key:"1obek4"}],["path",{d:"m16.71 13.88.7.71-2.82 2.82",key:"1rbuyh"}]],sc=u("coins",wr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const xr=[["path",{d:"m16.24 7.76-1.804 5.411a2 2 0 0 1-1.265 1.265L7.76 16.24l1.804-5.411a2 2 0 0 1 1.265-1.265z",key:"9ktpf1"}],["circle",{cx:"12",cy:"12",r:"10",key:"1mglay"}]],ic=u("compass",xr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const _r=[["rect",{width:"14",height:"14",x:"8",y:"8",rx:"2",ry:"2",key:"17jyea"}],["path",{d:"M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2",key:"zix9uf"}]],cc=u("copy",_r);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Er=[["path",{d:"M12 15V3",key:"m9g1x1"}],["path",{d:"M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4",key:"ih7n3h"}],["path",{d:"m7 10 5 5 5-5",key:"brsn70"}]],lc=u("download",Er);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Mr=[["circle",{cx:"12",cy:"12",r:"1",key:"41hilf"}],["circle",{cx:"19",cy:"12",r:"1",key:"1wjl8i"}],["circle",{cx:"5",cy:"12",r:"1",key:"1pcz8c"}]],dc=u("ellipsis",Mr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Sr=[["path",{d:"M15 3h6v6",key:"1q9fwt"}],["path",{d:"M10 14 21 3",key:"gplh6r"}],["path",{d:"M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6",key:"a6xqqp"}]],uc=u("external-link",Sr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Cr=[["path",{d:"M10.733 5.076a10.744 10.744 0 0 1 11.205 6.575 1 1 0 0 1 0 .696 10.747 10.747 0 0 1-1.444 2.49",key:"ct8e1f"}],["path",{d:"M14.084 14.158a3 3 0 0 1-4.242-4.242",key:"151rxh"}],["path",{d:"M17.479 17.499a10.75 10.75 0 0 1-15.417-5.151 1 1 0 0 1 0-.696 10.75 10.75 0 0 1 4.446-5.143",key:"13bj9a"}],["path",{d:"m2 2 20 20",key:"1ooewy"}]],fc=u("eye-off",Cr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Nr=[["path",{d:"M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0",key:"1nclc0"}],["circle",{cx:"12",cy:"12",r:"3",key:"1v7zrd"}]],hc=u("eye",Nr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Dr=[["path",{d:"M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z",key:"1rqfz7"}],["path",{d:"M14 2v4a2 2 0 0 0 2 2h4",key:"tnqrlb"}],["path",{d:"M10 9H8",key:"b1mrlr"}],["path",{d:"M16 13H8",key:"t4e002"}],["path",{d:"M16 17H8",key:"z1uh3a"}]],pc=u("file-text",Dr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Rr=[["path",{d:"M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z",key:"1rqfz7"}],["path",{d:"M14 2v4a2 2 0 0 0 2 2h4",key:"tnqrlb"}],["path",{d:"M12 12v6",key:"3ahymv"}],["path",{d:"m15 15-3-3-3 3",key:"15xj92"}]],mc=u("file-up",Rr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Pr=[["path",{d:"M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z",key:"1rqfz7"}],["path",{d:"M14 2v4a2 2 0 0 0 2 2h4",key:"tnqrlb"}],["path",{d:"m10 11 5 3-5 3v-6Z",key:"7ntvm4"}]],yc=u("file-video",Pr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Tr=[["path",{d:"M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z",key:"1rqfz7"}],["path",{d:"M12 9v4",key:"juzpu7"}],["path",{d:"M12 17h.01",key:"p32p05"}]],vc=u("file-warning",Tr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Ar=[["path",{d:"M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z",key:"1rqfz7"}],["path",{d:"M14 2v4a2 2 0 0 0 2 2h4",key:"tnqrlb"}]],gc=u("file",Ar);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Or=[["rect",{width:"18",height:"18",x:"3",y:"3",rx:"2",key:"afitv7"}],["path",{d:"M7 3v18",key:"bbkbws"}],["path",{d:"M3 7.5h4",key:"zfgn84"}],["path",{d:"M3 12h18",key:"1i2n21"}],["path",{d:"M3 16.5h4",key:"1230mu"}],["path",{d:"M17 3v18",key:"in4fa5"}],["path",{d:"M17 7.5h4",key:"myr1c1"}],["path",{d:"M17 16.5h4",key:"go4c1d"}]],bc=u("film",Or);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const $r=[["path",{d:"M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.072-2.143-.224-4.054 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.153.433-2.294 1-3a2.5 2.5 0 0 0 2.5 2.5z",key:"96xj49"}]],kc=u("flame",$r);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Ir=[["path",{d:"M2 9V5a2 2 0 0 1 2-2h3.9a2 2 0 0 1 1.69.9l.81 1.2a2 2 0 0 0 1.67.9H20a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2v-1",key:"fm4g5t"}],["path",{d:"M2 13h10",key:"pgb2dq"}],["path",{d:"m9 16 3-3-3-3",key:"6m91ic"}]],wc=u("folder-input",Ir);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Lr=[["path",{d:"m6 14 1.5-2.9A2 2 0 0 1 9.24 10H20a2 2 0 0 1 1.94 2.5l-1.54 6a2 2 0 0 1-1.95 1.5H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3.9a2 2 0 0 1 1.69.9l.81 1.2a2 2 0 0 0 1.67.9H18a2 2 0 0 1 2 2v2",key:"usdka0"}]],xc=u("folder-open",Lr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const jr=[["path",{d:"M12 10v6",key:"1bos4e"}],["path",{d:"M9 13h6",key:"1uhe8q"}],["path",{d:"M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z",key:"1kt360"}]],_c=u("folder-plus",jr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Fr=[["path",{d:"M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z",key:"1kt360"}]],Ec=u("folder",Fr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const zr=[["path",{d:"M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z",key:"1kt360"}],["path",{d:"m9.5 10.5 5 5",key:"ra9qjz"}],["path",{d:"m14.5 10.5-5 5",key:"l2rkpq"}]],Mc=u("folder-x",zr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Br=[["path",{d:"M10 20a1 1 0 0 0 .553.895l2 1A1 1 0 0 0 14 21v-7a2 2 0 0 1 .517-1.341L21.74 4.67A1 1 0 0 0 21 3H3a1 1 0 0 0-.742 1.67l7.225 7.989A2 2 0 0 1 10 14z",key:"sc7q7i"}]],Sc=u("funnel",Br);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Vr=[["path",{d:"m12 14 4-4",key:"9kzdfg"}],["path",{d:"M3.34 19a10 10 0 1 1 17.32 0",key:"19p75a"}]],Cc=u("gauge",Vr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Hr=[["path",{d:"M9 10h.01",key:"qbtxuw"}],["path",{d:"M15 10h.01",key:"1qmjsl"}],["path",{d:"M12 2a8 8 0 0 0-8 8v12l3-3 2.5 2.5L12 19l2.5 2.5L17 19l3 3V10a8 8 0 0 0-8-8z",key:"uwwb07"}]],Nc=u("ghost",Hr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const qr=[["circle",{cx:"12",cy:"12",r:"10",key:"1mglay"}],["path",{d:"M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20",key:"13o1zl"}],["path",{d:"M2 12h20",key:"9i4pu4"}]],Dc=u("globe",qr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Ur=[["path",{d:"M12 3v18",key:"108xh3"}],["path",{d:"M3 12h18",key:"1i2n21"}],["rect",{x:"3",y:"3",width:"18",height:"18",rx:"2",key:"h1oib"}]],Rc=u("grid-2x2",Ur);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Wr=[["line",{x1:"22",x2:"2",y1:"12",y2:"12",key:"1y58io"}],["path",{d:"M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z",key:"oot6mr"}],["line",{x1:"6",x2:"6.01",y1:"16",y2:"16",key:"sgf278"}],["line",{x1:"10",x2:"10.01",y1:"16",y2:"16",key:"1l4acy"}]],Pc=u("hard-drive",Wr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Yr=[["rect",{width:"18",height:"18",x:"3",y:"3",rx:"2",ry:"2",key:"1m3agn"}],["circle",{cx:"9",cy:"9",r:"2",key:"af1f0g"}],["path",{d:"m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21",key:"1xmnt7"}]],Tc=u("image",Yr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Zr=[["circle",{cx:"12",cy:"12",r:"10",key:"1mglay"}],["path",{d:"M12 16v-4",key:"1dtifu"}],["path",{d:"M12 8h.01",key:"e9boi3"}]],Ac=u("info",Zr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Xr=[["path",{d:"M2.586 17.414A2 2 0 0 0 2 18.828V21a1 1 0 0 0 1 1h3a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h1a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h.172a2 2 0 0 0 1.414-.586l.814-.814a6.5 6.5 0 1 0-4-4z",key:"1s6t7t"}],["circle",{cx:"16.5",cy:"7.5",r:".5",fill:"currentColor",key:"w0ekpg"}]],Oc=u("key-round",Xr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Kr=[["path",{d:"M12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83z",key:"zw3jo"}],["path",{d:"M2 12a1 1 0 0 0 .58.91l8.6 3.91a2 2 0 0 0 1.65 0l8.58-3.9A1 1 0 0 0 22 12",key:"1wduqc"}],["path",{d:"M2 17a1 1 0 0 0 .58.91l8.6 3.91a2 2 0 0 0 1.65 0l8.58-3.9A1 1 0 0 0 22 17",key:"kqbvx6"}]],$c=u("layers",Kr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Gr=[["rect",{width:"7",height:"7",x:"3",y:"3",rx:"1",key:"1g98yp"}],["rect",{width:"7",height:"7",x:"14",y:"3",rx:"1",key:"6d4xhi"}],["rect",{width:"7",height:"7",x:"14",y:"14",rx:"1",key:"nxv5o0"}],["rect",{width:"7",height:"7",x:"3",y:"14",rx:"1",key:"1bb6yr"}]],Ic=u("layout-grid",Gr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Qr=[["path",{d:"m16 6 4 14",key:"ji33uf"}],["path",{d:"M12 6v14",key:"1n7gus"}],["path",{d:"M8 8v12",key:"1gg7y9"}],["path",{d:"M4 4v16",key:"6qkkli"}]],Lc=u("library",Qr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Jr=[["path",{d:"M15 14c.2-1 .7-1.7 1.5-2.5 1-.9 1.5-2.2 1.5-3.5A6 6 0 0 0 6 8c0 1 .2 2.2 1.5 3.5.7.7 1.3 1.5 1.5 2.5",key:"1gvzjb"}],["path",{d:"M9 18h6",key:"x1upvd"}],["path",{d:"M10 22h4",key:"ceow96"}]],jc=u("lightbulb",Jr);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const ea=[["path",{d:"M9 17H7A5 5 0 0 1 7 7h2",key:"8i5ue5"}],["path",{d:"M15 7h2a5 5 0 1 1 0 10h-2",key:"1b9ql8"}],["line",{x1:"8",x2:"16",y1:"12",y2:"12",key:"1jonct"}]],Fc=u("link-2",ea);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const ta=[["path",{d:"m3 17 2 2 4-4",key:"1jhpwq"}],["path",{d:"m3 7 2 2 4-4",key:"1obspn"}],["path",{d:"M13 6h8",key:"15sg57"}],["path",{d:"M13 12h8",key:"h98zly"}],["path",{d:"M13 18h8",key:"oe0vm4"}]],zc=u("list-checks",ta);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const na=[["path",{d:"M21 12a9 9 0 1 1-6.219-8.56",key:"13zald"}]],Bc=u("loader-circle",na);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const oa=[["rect",{width:"18",height:"11",x:"3",y:"11",rx:"2",ry:"2",key:"1w4ew1"}],["path",{d:"M7 11V7a5 5 0 0 1 9.9-1",key:"1mm8w8"}]],Vc=u("lock-open",oa);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const ra=[["rect",{width:"18",height:"11",x:"3",y:"11",rx:"2",ry:"2",key:"1w4ew1"}],["path",{d:"M7 11V7a5 5 0 0 1 10 0v4",key:"fwvmzm"}]],Hc=u("lock",ra);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const aa=[["path",{d:"M15 3h6v6",key:"1q9fwt"}],["path",{d:"m21 3-7 7",key:"1l2asr"}],["path",{d:"m3 21 7-7",key:"tjx5ai"}],["path",{d:"M9 21H3v-6",key:"wtvkvv"}]],qc=u("maximize-2",aa);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const sa=[["path",{d:"m14 10 7-7",key:"oa77jy"}],["path",{d:"M20 10h-6V4",key:"mjg0md"}],["path",{d:"m3 21 7-7",key:"tjx5ai"}],["path",{d:"M4 14h6v6",key:"rmj7iw"}]],Uc=u("minimize-2",sa);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const ia=[["rect",{x:"14",y:"4",width:"4",height:"16",rx:"1",key:"zuxfzm"}],["rect",{x:"6",y:"4",width:"4",height:"16",rx:"1",key:"1okwgv"}]],Wc=u("pause",ia);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const ca=[["path",{d:"M12 20h9",key:"t2du7b"}],["path",{d:"M16.376 3.622a1 1 0 0 1 3.002 3.002L7.368 18.635a2 2 0 0 1-.855.506l-2.872.838a.5.5 0 0 1-.62-.62l.838-2.872a2 2 0 0 1 .506-.854z",key:"1ykcvy"}]],Yc=u("pen-line",ca);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const la=[["polygon",{points:"6 3 20 12 6 21 6 3",key:"1oa8hb"}]],Zc=u("play",la);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const da=[["path",{d:"M12 22v-5",key:"1ega77"}],["path",{d:"M9 8V2",key:"14iosj"}],["path",{d:"M15 8V2",key:"18g5xt"}],["path",{d:"M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V8Z",key:"osxo6l"}]],Xc=u("plug",da);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const ua=[["path",{d:"M5 12h14",key:"1ays0h"}],["path",{d:"M12 5v14",key:"s699le"}]],Kc=u("plus",ua);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const fa=[["path",{d:"M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8",key:"v9h5vc"}],["path",{d:"M21 3v5h-5",key:"1q7to0"}],["path",{d:"M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16",key:"3uifl3"}],["path",{d:"M8 16H3v5",key:"1cv678"}]],Gc=u("refresh-cw",fa);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const ha=[["path",{d:"M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8",key:"1357e3"}],["path",{d:"M3 3v5h5",key:"1xhq8a"}]],Qc=u("rotate-ccw",ha);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const pa=[["path",{d:"M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8",key:"1p45f6"}],["path",{d:"M21 3v5h-5",key:"1q7to0"}]],Jc=u("rotate-cw",pa);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const ma=[["path",{d:"M15.2 3a2 2 0 0 1 1.4.6l3.8 3.8a2 2 0 0 1 .6 1.4V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z",key:"1c8476"}],["path",{d:"M17 21v-7a1 1 0 0 0-1-1H8a1 1 0 0 0-1 1v7",key:"1ydtos"}],["path",{d:"M7 3v4a1 1 0 0 0 1 1h7",key:"t51u73"}]],el=u("save",ma);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const ya=[["path",{d:"M3 7V5a2 2 0 0 1 2-2h2",key:"aa7l1z"}],["path",{d:"M17 3h2a2 2 0 0 1 2 2v2",key:"4qcy5o"}],["path",{d:"M21 17v2a2 2 0 0 1-2 2h-2",key:"6vwrx8"}],["path",{d:"M7 21H5a2 2 0 0 1-2-2v-2",key:"ioqczr"}],["circle",{cx:"12",cy:"12",r:"3",key:"1v7zrd"}],["path",{d:"m16 16-1.9-1.9",key:"1dq9hf"}]],tl=u("scan-search",ya);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const va=[["path",{d:"M15 12h-5",key:"r7krc0"}],["path",{d:"M15 8h-5",key:"1khuty"}],["path",{d:"M19 17V5a2 2 0 0 0-2-2H4",key:"zz82l3"}],["path",{d:"M8 21h12a2 2 0 0 0 2-2v-1a1 1 0 0 0-1-1H11a1 1 0 0 0-1 1v1a2 2 0 1 1-4 0V5a2 2 0 1 0-4 0v2a1 1 0 0 0 1 1h3",key:"1ph1d7"}]],nl=u("scroll-text",va);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const ga=[["path",{d:"m21 21-4.34-4.34",key:"14j7rj"}],["circle",{cx:"11",cy:"11",r:"8",key:"4ej97u"}]],ol=u("search",ga);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const ba=[["path",{d:"M20 7h-9",key:"3s1dr2"}],["path",{d:"M14 17H5",key:"gfn3mx"}],["circle",{cx:"17",cy:"17",r:"3",key:"18b49y"}],["circle",{cx:"7",cy:"7",r:"3",key:"dfmy0x"}]],rl=u("settings-2",ba);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const ka=[["rect",{width:"20",height:"8",x:"2",y:"2",rx:"2",ry:"2",key:"ngkwjq"}],["rect",{width:"20",height:"8",x:"2",y:"14",rx:"2",ry:"2",key:"iecqi9"}],["line",{x1:"6",x2:"6.01",y1:"6",y2:"6",key:"16zg32"}],["line",{x1:"6",x2:"6.01",y1:"18",y2:"18",key:"nzw8ys"}]],al=u("server",ka);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const wa=[["path",{d:"M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z",key:"oel41y"}],["path",{d:"M12 8v4",key:"1got3b"}],["path",{d:"M12 16h.01",key:"1drbdi"}]],sl=u("shield-alert",wa);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const xa=[["path",{d:"M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z",key:"oel41y"}],["path",{d:"m9 12 2 2 4-4",key:"dzmm74"}]],il=u("shield-check",xa);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const _a=[["path",{d:"M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z",key:"oel41y"}]],cl=u("shield",_a);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Ea=[["path",{d:"M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4Z",key:"hou9p0"}],["path",{d:"M3 6h18",key:"d0wm0j"}],["path",{d:"M16 10a4 4 0 0 1-8 0",key:"1ltviw"}]],ll=u("shopping-bag",Ea);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Ma=[["line",{x1:"21",x2:"14",y1:"4",y2:"4",key:"obuewd"}],["line",{x1:"10",x2:"3",y1:"4",y2:"4",key:"1q6298"}],["line",{x1:"21",x2:"12",y1:"12",y2:"12",key:"1iu8h1"}],["line",{x1:"8",x2:"3",y1:"12",y2:"12",key:"ntss68"}],["line",{x1:"21",x2:"16",y1:"20",y2:"20",key:"14d8ph"}],["line",{x1:"12",x2:"3",y1:"20",y2:"20",key:"m0wm8r"}],["line",{x1:"14",x2:"14",y1:"2",y2:"6",key:"14e1ph"}],["line",{x1:"8",x2:"8",y1:"10",y2:"14",key:"1i6ji0"}],["line",{x1:"16",x2:"16",y1:"18",y2:"22",key:"1lctlv"}]],dl=u("sliders-horizontal",Ma);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Sa=[["line",{x1:"4",x2:"4",y1:"21",y2:"14",key:"1p332r"}],["line",{x1:"4",x2:"4",y1:"10",y2:"3",key:"gb41h5"}],["line",{x1:"12",x2:"12",y1:"21",y2:"12",key:"hf2csr"}],["line",{x1:"12",x2:"12",y1:"8",y2:"3",key:"1kfi7u"}],["line",{x1:"20",x2:"20",y1:"21",y2:"16",key:"1lhrwl"}],["line",{x1:"20",x2:"20",y1:"12",y2:"3",key:"16vvfq"}],["line",{x1:"2",x2:"6",y1:"14",y2:"14",key:"1uebub"}],["line",{x1:"10",x2:"14",y1:"8",y2:"8",key:"1yglbp"}],["line",{x1:"18",x2:"22",y1:"16",y2:"16",key:"1jxqpz"}]],ul=u("sliders-vertical",Sa);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Ca=[["rect",{width:"14",height:"20",x:"5",y:"2",rx:"2",ry:"2",key:"1yt0o3"}],["path",{d:"M12 18h.01",key:"mhygvu"}]],fl=u("smartphone",Ca);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Na=[["path",{d:"M2 13a6 6 0 1 0 12 0 4 4 0 1 0-8 0 2 2 0 0 0 4 0",key:"hneq2s"}],["circle",{cx:"10",cy:"13",r:"8",key:"194lz3"}],["path",{d:"M2 21h12c4.4 0 8-3.6 8-8V7a2 2 0 1 0-4 0v6",key:"ixqyt7"}],["path",{d:"M18 3 19.1 5.2",key:"9tjm43"}],["path",{d:"M22 3 20.9 5.2",key:"j3odrs"}]],hl=u("snail",Na);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Da=[["path",{d:"M9.937 15.5A2 2 0 0 0 8.5 14.063l-6.135-1.582a.5.5 0 0 1 0-.962L8.5 9.936A2 2 0 0 0 9.937 8.5l1.582-6.135a.5.5 0 0 1 .963 0L14.063 8.5A2 2 0 0 0 15.5 9.937l6.135 1.581a.5.5 0 0 1 0 .964L15.5 14.063a2 2 0 0 0-1.437 1.437l-1.582 6.135a.5.5 0 0 1-.963 0z",key:"4pj2yx"}],["path",{d:"M20 3v4",key:"1olli1"}],["path",{d:"M22 5h-4",key:"1gvqau"}],["path",{d:"M4 17v2",key:"vumght"}],["path",{d:"M5 18H3",key:"zchphs"}]],pl=u("sparkles",Da);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Ra=[["path",{d:"M21 10.5V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h12.5",key:"1uzm8b"}],["path",{d:"m9 11 3 3L22 4",key:"1pflzl"}]],ml=u("square-check-big",Ra);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Pa=[["rect",{width:"18",height:"18",x:"3",y:"3",rx:"2",key:"afitv7"}],["path",{d:"M8 12h8",key:"1wcyev"}]],yl=u("square-minus",Pa);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Ta=[["rect",{width:"18",height:"18",x:"3",y:"3",rx:"2",key:"afitv7"}]],vl=u("square",Ta);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Aa=[["path",{d:"M11.525 2.295a.53.53 0 0 1 .95 0l2.31 4.679a2.123 2.123 0 0 0 1.595 1.16l5.166.756a.53.53 0 0 1 .294.904l-3.736 3.638a2.123 2.123 0 0 0-.611 1.878l.882 5.14a.53.53 0 0 1-.771.56l-4.618-2.428a2.122 2.122 0 0 0-1.973 0L6.396 21.01a.53.53 0 0 1-.77-.56l.881-5.139a2.122 2.122 0 0 0-.611-1.879L2.16 9.795a.53.53 0 0 1 .294-.906l5.165-.755a2.122 2.122 0 0 0 1.597-1.16z",key:"r04s7s"}]],gl=u("star",Aa);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Oa=[["path",{d:"M11 2v2",key:"1539x4"}],["path",{d:"M5 2v2",key:"1yf1q8"}],["path",{d:"M5 3H4a2 2 0 0 0-2 2v4a6 6 0 0 0 12 0V5a2 2 0 0 0-2-2h-1",key:"rb5t3r"}],["path",{d:"M8 15a6 6 0 0 0 12 0v-3",key:"x18d4x"}],["circle",{cx:"20",cy:"10",r:"2",key:"ts1r5v"}]],bl=u("stethoscope",Oa);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const $a=[["path",{d:"M12.586 2.586A2 2 0 0 0 11.172 2H4a2 2 0 0 0-2 2v7.172a2 2 0 0 0 .586 1.414l8.704 8.704a2.426 2.426 0 0 0 3.42 0l6.58-6.58a2.426 2.426 0 0 0 0-3.42z",key:"vktsd0"}],["circle",{cx:"7.5",cy:"7.5",r:".5",fill:"currentColor",key:"kqv944"}]],kl=u("tag",$a);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Ia=[["circle",{cx:"12",cy:"12",r:"10",key:"1mglay"}],["circle",{cx:"12",cy:"12",r:"6",key:"1vlfrh"}],["circle",{cx:"12",cy:"12",r:"2",key:"1c9p78"}]],wl=u("target",Ia);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const La=[["path",{d:"M12 19h8",key:"baeox8"}],["path",{d:"m4 17 6-6-6-6",key:"1yngyt"}]],xl=u("terminal",La);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const ja=[["path",{d:"M14 4v10.54a4 4 0 1 1-4 0V4a2 2 0 0 1 4 0Z",key:"17jzev"}]],_l=u("thermometer",ja);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Fa=[["path",{d:"M3 6h18",key:"d0wm0j"}],["path",{d:"M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6",key:"4alrt4"}],["path",{d:"M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2",key:"v07s0e"}],["line",{x1:"10",x2:"10",y1:"11",y2:"17",key:"1uufr5"}],["line",{x1:"14",x2:"14",y1:"11",y2:"17",key:"xtxkd"}]],El=u("trash-2",Fa);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const za=[["path",{d:"m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3",key:"wmoenq"}],["path",{d:"M12 9v4",key:"juzpu7"}],["path",{d:"M12 17h.01",key:"p32p05"}]],Ml=u("triangle-alert",za);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Ba=[["path",{d:"M7 21h10",key:"1b0cd5"}],["rect",{width:"20",height:"14",x:"2",y:"3",rx:"2",key:"48i651"}]],Sl=u("tv-minimal",Ba);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Va=[["path",{d:"m17 2-5 5-5-5",key:"16satq"}],["rect",{width:"20",height:"15",x:"2",y:"7",rx:"2",key:"1e6viu"}]],Cl=u("tv",Va);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Ha=[["path",{d:"M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2",key:"975kel"}],["circle",{cx:"12",cy:"7",r:"4",key:"17ys0d"}]],Nl=u("user",Ha);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const qa=[["path",{d:"M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2",key:"1yyitq"}],["path",{d:"M16 3.128a4 4 0 0 1 0 7.744",key:"16gr8j"}],["path",{d:"M22 21v-2a4 4 0 0 0-3-3.87",key:"kshegd"}],["circle",{cx:"9",cy:"7",r:"4",key:"nufk8"}]],Dl=u("users",qa);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Ua=[["path",{d:"m21.64 3.64-1.28-1.28a1.21 1.21 0 0 0-1.72 0L2.36 18.64a1.21 1.21 0 0 0 0 1.72l1.28 1.28a1.2 1.2 0 0 0 1.72 0L21.64 5.36a1.2 1.2 0 0 0 0-1.72",key:"ul74o6"}],["path",{d:"m14 7 3 3",key:"1r5n42"}],["path",{d:"M5 6v4",key:"ilb8ba"}],["path",{d:"M19 14v4",key:"blhpug"}],["path",{d:"M10 2v2",key:"7u0qdc"}],["path",{d:"M7 8H3",key:"zfb6yr"}],["path",{d:"M21 16h-4",key:"1cnmox"}],["path",{d:"M11 3H9",key:"1obp7u"}]],Rl=u("wand-sparkles",Ua);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Wa=[["path",{d:"M12 20h.01",key:"zekei9"}],["path",{d:"M2 8.82a15 15 0 0 1 20 0",key:"dnpr2z"}],["path",{d:"M5 12.859a10 10 0 0 1 14 0",key:"1x1e6c"}],["path",{d:"M8.5 16.429a5 5 0 0 1 7 0",key:"1bycff"}]],Pl=u("wifi",Wa);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Ya=[["path",{d:"M18 6 6 18",key:"1bl5f8"}],["path",{d:"m6 6 12 12",key:"d8bk6v"}]],Tl=u("x",Ya);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Za=[["path",{d:"M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z",key:"cbrjhi"}]],Al=u("wrench",Za);/**
 * @license lucide-react v0.511.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const Xa=[["path",{d:"M4 14a1 1 0 0 1-.78-1.63l9.9-10.2a.5.5 0 0 1 .86.46l-1.92 6.02A1 1 0 0 0 13 10h7a1 1 0 0 1 .78 1.63l-9.9 10.2a.5.5 0 0 1-.86-.46l1.92-6.02A1 1 0 0 0 11 14z",key:"1xq2db"}]],Ol=u("zap",Xa);var Ka=Object.defineProperty,Te=(e,t)=>Ka(e,"name",{value:t,configurable:!0}),sn=!!(typeof window<"u"&&window.document&&window.document.createElement);function ge(e,t,{checkForDefaultPrevented:n=!0}={}){return Te(function(a){if(e==null||e(a),n===!1||!a||!a.defaultPrevented)return t==null?void 0:t(a)},"handleEvent")}Te(ge,"composeEventHandlers");function Ga(e){var t;if(!sn)throw new Error("Cannot access window outside of the DOM");return((t=e==null?void 0:e.ownerDocument)==null?void 0:t.defaultView)??window}Te(Ga,"getOwnerWindow");function ht(e){if(!sn)throw new Error("Cannot access document outside of the DOM");return(e==null?void 0:e.ownerDocument)??document}Te(ht,"getOwnerDocument");function cn(e,t=!1){const{activeElement:n}=ht(e);if(!(n!=null&&n.nodeName))return null;if(ln(n)&&n.contentDocument)return cn(n.contentDocument.body,t);if(t){const o=n.getAttribute("aria-activedescendant");if(o){const a=ht(n).getElementById(o);if(a)return a}}return n}Te(cn,"getActiveElement");function ln(e){return e.tagName==="IFRAME"}Te(ln,"isFrame");var Qa=Object.defineProperty,_t=(e,t)=>Qa(e,"name",{value:t,configurable:!0});function pt(e,t){if(typeof e=="function")return e(t);e!=null&&(e.current=t)}_t(pt,"setRef");function dn(...e){return t=>{let n=!1;const o=e.map(a=>{const s=pt(a,t);return!n&&typeof s=="function"&&(n=!0),s});if(n)return()=>{for(let a=0;a<o.length;a++){const s=o[a];typeof s=="function"?s():pt(e[a],null)}}}}_t(dn,"composeRefs");function Ae(...e){return c.useCallback(dn(...e),e)}_t(Ae,"useComposedRefs");var Ja=Object.defineProperty,Q=(e,t)=>Ja(e,"name",{value:t,configurable:!0});function es(e,t){const n=c.createContext(t);n.displayName=e+"Context";const o=Q(s=>{const{children:i,...l}=s,h=c.useMemo(()=>l,Object.values(l));return R.jsx(n.Provider,{value:h,children:i})},"Provider");o.displayName=e+"Provider";function a(s,i={}){const{optional:l=!1}=i,h=c.useContext(n);if(h)return h;if(t!==void 0)return t;if(!l)throw new Error(`\`${s}\` must be used within \`${e}\``)}return Q(a,"useContext"),[o,a]}Q(es,"createContext");function un(e,t=[]){let n=[];function o(s,i){const l=c.createContext(i);l.displayName=s+"Context";const h=n.length;n=[...n,i];const d=Q(r=>{var y;const{scope:f,children:w,...g}=r,v=((y=f==null?void 0:f[e])==null?void 0:y[h])||l,k=c.useMemo(()=>g,Object.values(g));return R.jsx(v.Provider,{value:k,children:w})},"Provider");d.displayName=s+"Provider";function p(r,f,w={}){var y;const{optional:g=!1}=w,v=((y=f==null?void 0:f[e])==null?void 0:y[h])||l,k=c.useContext(v);if(k)return k;if(i!==void 0)return i;if(!g)throw new Error(`\`${r}\` must be used within \`${s}\``)}return Q(p,"useContext"),[d,p]}Q(o,"createContext");const a=Q(()=>{const s=n.map(i=>c.createContext(i));return Q(function(l){const h=(l==null?void 0:l[e])||s;return c.useMemo(()=>({[`__scope${e}`]:{...l,[e]:h}}),[l,h])},"useScope")},"createScope");return a.scopeName=e,[o,fn(a,...t)]}Q(un,"createContextScope");function fn(...e){const t=e[0];if(e.length===1)return t;const n=Q(()=>{const o=e.map(a=>({useScope:a(),scopeName:a.scopeName}));return Q(function(s){const i=o.reduce((l,{useScope:h,scopeName:d})=>{const r=h(s)[`__scope${d}`];return{...l,...r}},{});return c.useMemo(()=>({[`__scope${t.scopeName}`]:i}),[i])},"useComposedScopes")},"createScope");return n.scopeName=t.scopeName,n}Q(fn,"composeContextScopes");var fe=globalThis!=null&&globalThis.document?c.useLayoutEffect:()=>{},ts=Object.defineProperty,ns=(e,t)=>ts(e,"name",{value:t,configurable:!0}),os=Pe[" useId ".trim().toString()]||(()=>{}),rs=0;function Ke(e){const[t,n]=c.useState(os());return fe(()=>{e||n(o=>o??String(rs++))},[e]),e||(t?`radix-${t}`:"")}ns(Ke,"useId");var as=Object.defineProperty,ss=(e,t)=>as(e,"name",{value:t,configurable:!0}),Wt=Pe[" useEffectEvent ".trim().toString()],Yt=Pe[" useInsertionEffect ".trim().toString()];function hn(e){if(typeof Wt=="function")return Wt(e);const t=c.useRef(()=>{throw new Error("Cannot call an event handler while rendering.")});return typeof Yt=="function"?Yt(()=>{t.current=e}):fe(()=>{t.current=e}),c.useMemo(()=>((...n)=>{var o;return(o=t.current)==null?void 0:o.call(t,...n)}),[])}ss(hn,"useEffectEvent");var is=Object.defineProperty,Be=(e,t)=>is(e,"name",{value:t,configurable:!0}),cs=Pe[" useInsertionEffect ".trim().toString()]||fe;function pn({prop:e,defaultProp:t,onChange:n=Be(()=>{},"onChange"),caller:o}){const[a,s,i]=mn({defaultProp:t,onChange:n}),l=e!==void 0,h=l?e:a,d=c.useCallback(p=>{var r;if(l){const f=yn(p)?p(e):p;f!==e&&((r=i.current)==null||r.call(i,f))}else s(p)},[l,e,s,i]);return[h,d]}Be(pn,"useControllableState");function mn({defaultProp:e,onChange:t}){const[n,o]=c.useState(e),a=c.useRef(n),s=c.useRef(t);return cs(()=>{s.current=t},[t]),c.useEffect(()=>{var i;a.current!==n&&((i=s.current)==null||i.call(s,n),a.current=n)},[n,a]),[n,o,s]}Be(mn,"useUncontrolledState");function yn(e){return typeof e=="function"}Be(yn,"isFunction");var Zt=Symbol("RADIX:SYNC_STATE");function ls(e,t,n,o){const{prop:a,defaultProp:s,onChange:i,caller:l}=t,h=a!==void 0,d=hn(i),p=[{...n,state:s}];o&&p.push(o);const[r,f]=c.useReducer((k,y)=>{if(y.type===Zt)return{...k,state:y.state};const S=e(k,y);return h&&!Object.is(S.state,k.state)&&d(S.state),S},...p),w=r.state,g=c.useRef(w);c.useEffect(()=>{g.current!==w&&(g.current=w,h||d(w))},[w,g,h]);const v=c.useMemo(()=>a!==void 0?{...r,state:a}:r,[r,a]);return c.useEffect(()=>{h&&!Object.is(a,r.state)&&f({type:Zt,state:a})},[a,r.state,h]),[v,f]}Be(ls,"useControllableStateReducer");var ds=Object.defineProperty,Y=(e,t)=>ds(e,"name",{value:t,configurable:!0});function et(e){const t=c.forwardRef((n,o)=>{let{children:a,...s}=n,i=null,l=!1;const h=[];a=xn(a),c.Children.forEach(a,f=>{var w;if(kn(f)){l=!0;const g=f;let v="child"in g.props?g.props.child:g.props.children;for(;Et(v)&&typeof Je=="function";)v=Je(v._payload);i=fs(g,v),h.push((w=i==null?void 0:i.props)==null?void 0:w.children)}else h.push(f)}),i?i=c.cloneElement(i,void 0,h):!l&&c.Children.count(a)===1&&c.isValidElement(a)&&(i=a);const d=i?bn(i):void 0,p=Ae(o,d);if(!i){if(a||a===0)throw new Error(l?ms(e):ps(e));return a}const r=gn(s,i.props??{});return i.type!==c.Fragment&&(r.ref=o?p:d),c.cloneElement(i,r)});return t.displayName=`${e}.Slot`,t}Y(et,"createSlot");var $l=et("Slot"),vn=Symbol.for("radix.slottable");function us(e){const t=Y(n=>"child"in n?n.children(n.child):n.children,"Slottable");return t.displayName=`${e}.Slottable`,t.__radixId=vn,t}Y(us,"createSlottable");var fs=Y((e,t)=>"child"in e.props?c.isValidElement(t)?c.cloneElement(t,void 0,e.props.children(t.props.children)):null:c.isValidElement(t)?t:null,"getSlottableElementFromSlottable");function gn(e,t){const n={...t};for(const o in t){const a=e[o],s=t[o];/^on[A-Z]/.test(o)?a&&s?n[o]=(...l)=>{const h=s(...l);return a(...l),h}:a&&(n[o]=a):o==="style"?n[o]={...a,...s}:o==="className"?n[o]=[a,s].filter(Boolean).join(" "):o==="aria-describedby"&&(n[o]=_n(s,a))}return{...e,...n}}Y(gn,"mergeProps");function bn(e){var o,a;let t=(o=Object.getOwnPropertyDescriptor(e.props,"ref"))==null?void 0:o.get,n=t&&"isReactWarning"in t&&t.isReactWarning;return n?e.ref:(t=(a=Object.getOwnPropertyDescriptor(e,"ref"))==null?void 0:a.get,n=t&&"isReactWarning"in t&&t.isReactWarning,n?e.props.ref:e.props.ref||e.ref)}Y(bn,"getElementRef");function kn(e){return c.isValidElement(e)&&typeof e.type=="function"&&"__radixId"in e.type&&e.type.__radixId===vn}Y(kn,"isSlottable");var hs=Symbol.for("react.lazy");function Et(e){return e!=null&&typeof e=="object"&&"$$typeof"in e&&e.$$typeof===hs&&"_payload"in e&&wn(e._payload)}Y(Et,"isLazyComponent");function wn(e){return typeof e=="object"&&e!==null&&"then"in e}Y(wn,"isPromiseLike");function xn(e){let t=e;for(;Et(t)&&typeof Je=="function";)t=Je(t._payload);return t}Y(xn,"useUnwrappedLazy");function _n(...e){const t=new Set;for(const n of e)if(typeof n=="string")for(const o of String(n).trim().split(/\s+/))o&&t.add(o);return t.size>0?Array.from(t).join(" "):void 0}Y(_n,"concatAriaDescribedby");var ps=Y(e=>`${e} failed to slot onto its children. Expected a single React element child or \`Slottable\`.`,"createSlotError"),ms=Y(e=>`${e} failed to slot onto its \`Slottable\`. Expected \`Slottable\` to receive a single React element child.`,"createSlottableError"),Je=Pe[" use ".trim().toString()],ys=Object.defineProperty,vs=(e,t)=>ys(e,"name",{value:t,configurable:!0}),gs=["a","button","div","form","h2","h3","img","input","label","li","nav","ol","p","select","span","svg","ul"],ke=gs.reduce((e,t)=>{const n=et(`Primitive.${t}`),o=c.forwardRef((a,s)=>{const{asChild:i,...l}=a,h=i?n:t;return typeof window<"u"&&(window[Symbol.for("radix-ui")]=!0),R.jsx(h,{...l,ref:s})});return o.displayName=`Primitive.${t}`,{...e,[t]:o}},{});function En(e,t){e&&rn.flushSync(()=>e.dispatchEvent(t))}vs(En,"dispatchDiscreteCustomEvent");var bs=Object.defineProperty,ks=(e,t)=>bs(e,"name",{value:t,configurable:!0}),Xt=Pe[" useInsertionEffect ".trim().toString()];function Re(e){const t=c.useRef(e);return typeof Xt=="function"?Xt(()=>{t.current=e}):fe(()=>{t.current=e}),c.useMemo(()=>((...n)=>{var o;return(o=t.current)==null?void 0:o.call(t,...n)}),[])}ks(Re,"useCallbackRef");var ws=Object.defineProperty,j=(e,t)=>ws(e,"name",{value:t,configurable:!0}),mt="dismissableLayer.update",xs="dismissableLayer.pointerDownOutside",_s="dismissableLayer.focusOutside",Kt,Mn=c.createContext({layers:new Set,layersWithOutsidePointerEventsDisabled:new Set,branches:new Set,dismissableSurfaces:new Set}),Es=c.forwardRef(j(function(t,n){const{disableOutsidePointerEvents:o=!1,deferPointerDownOutside:a=!1,onEscapeKeyDown:s,onPointerDownOutside:i,onFocusOutside:l,onInteractOutside:h,onDismiss:d,...p}=t,r=c.useContext(Mn),[f,w]=c.useState(null),g=(f==null?void 0:f.ownerDocument)??(globalThis==null?void 0:globalThis.document),[,v]=c.useState({}),k=Ae(n,w),y=Array.from(r.layers),[S]=[...r.layersWithOutsidePointerEventsDisabled].slice(-1),b=S?y.indexOf(S):-1,E=f?y.indexOf(f):-1,_=r.layersWithOutsidePointerEventsDisabled.size>0,N=E>=b,M=c.useRef(!1),O=Cn(D=>{i==null||i(D),h==null||h(D),D.defaultPrevented||d==null||d()},{ownerDocument:g,deferPointerDownOutside:a,isDeferredPointerDownOutsideRef:M,dismissableSurfaces:r.dismissableSurfaces,shouldHandlePointerDownOutside:c.useCallback(D=>{if(!(D instanceof Node))return!1;const ie=[...r.branches].some(X=>X.contains(D));return N&&!ie},[r.branches,N])}),F=Nn(D=>{if(a&&M.current)return;const ie=D.target;[...r.branches].some(be=>be.contains(ie))||(l==null||l(D),h==null||h(D),D.defaultPrevented||d==null||d())},g),pe=f?E===y.length-1:!1,U=Re(D=>{D.key==="Escape"&&(s==null||s(D),!D.defaultPrevented&&d&&(D.preventDefault(),d()))});return c.useEffect(()=>{if(pe)return g.addEventListener("keydown",U,{capture:!0}),()=>g.removeEventListener("keydown",U,{capture:!0})},[g,pe,U]),c.useEffect(()=>{if(f)return o&&(r.layersWithOutsidePointerEventsDisabled.size===0&&(Kt=g.body.style.pointerEvents,g.body.style.pointerEvents="none"),r.layersWithOutsidePointerEventsDisabled.add(f)),r.layers.add(f),yt(),()=>{o&&(r.layersWithOutsidePointerEventsDisabled.delete(f),r.layersWithOutsidePointerEventsDisabled.size===0&&(g.body.style.pointerEvents=Kt))}},[f,g,o,r]),c.useEffect(()=>()=>{f&&(r.layers.delete(f),r.layersWithOutsidePointerEventsDisabled.delete(f),yt())},[f,r]),c.useEffect(()=>{const D=j(()=>v({}),"handleUpdate");return document.addEventListener(mt,D),()=>document.removeEventListener(mt,D)},[]),R.jsx(ke.div,{...p,ref:k,style:{pointerEvents:_?N?"auto":"none":void 0,...t.style},onFocusCapture:ge(t.onFocusCapture,F.onFocusCapture),onBlurCapture:ge(t.onBlurCapture,F.onBlurCapture),onPointerDownCapture:ge(t.onPointerDownCapture,O.onPointerDownCapture)})},"DismissableLayer"));function Sn(){const e=c.useContext(Mn),[t,n]=c.useState(null);return c.useEffect(()=>{if(t)return e.dismissableSurfaces.add(t),()=>{e.dismissableSurfaces.delete(t)}},[t,e.dismissableSurfaces]),n}j(Sn,"useDismissableLayerSurface");var Ms=j(()=>!0,"IS_TRUE");function Cn(e,t){const{ownerDocument:n=globalThis==null?void 0:globalThis.document,deferPointerDownOutside:o=!1,isDeferredPointerDownOutsideRef:a,dismissableSurfaces:s,shouldHandlePointerDownOutside:i=Ms}=t,l=Re(e),h=c.useRef(!1),d=c.useRef(!1),p=c.useRef(new Map),r=c.useRef(()=>{});return c.useEffect(()=>{function f(){d.current=!1,a.current=!1,p.current.clear()}j(f,"resetOutsideInteraction");function w(){return Array.from(p.current.values()).some(Boolean)}j(w,"isOutsideInteractionIntercepted");function g(b){if(!d.current)return;const E=b.target;E instanceof Node&&[...s].some(N=>N.contains(E))||p.current.set(b.type,!0),b.type==="click"&&window.setTimeout(()=>{d.current&&r.current()},0)}j(g,"handleInteractionCapture");function v(b){d.current&&p.current.set(b.type,!1)}j(v,"handleInteractionBubble");const k=j(b=>{if(b.target&&!h.current){let E=function(){n.removeEventListener("click",r.current);const N=w();f(),N||Mt(xs,l,_,{discrete:!0})};if(j(E,"handleAndDispatchPointerDownOutsideEvent"),!i(b.target)){n.removeEventListener("click",r.current),f(),h.current=!1;return}const _={originalEvent:b};d.current=!0,a.current=o&&b.button===0,p.current.clear(),!o||b.button!==0?E():(n.removeEventListener("click",r.current),r.current=E,n.addEventListener("click",r.current,{once:!0}))}else n.removeEventListener("click",r.current),f();h.current=!1},"handlePointerDown"),y=["pointerup","mousedown","mouseup","touchstart","touchend","click"];for(const b of y)n.addEventListener(b,g,!0),n.addEventListener(b,v);const S=window.setTimeout(()=>{n.addEventListener("pointerdown",k)},0);return()=>{window.clearTimeout(S),n.removeEventListener("pointerdown",k),n.removeEventListener("click",r.current);for(const b of y)n.removeEventListener(b,g,!0),n.removeEventListener(b,v)}},[n,l,o,a,s,i]),{onPointerDownCapture:j(()=>h.current=!0,"onPointerDownCapture")}}j(Cn,"usePointerDownOutside");function Nn(e,t=globalThis==null?void 0:globalThis.document){const n=Re(e),o=c.useRef(!1);return c.useEffect(()=>{const a=j(s=>{s.target&&!o.current&&Mt(_s,n,{originalEvent:s},{discrete:!1})},"handleFocus");return t.addEventListener("focusin",a),()=>t.removeEventListener("focusin",a)},[t,n]),{onFocusCapture:j(()=>o.current=!0,"onFocusCapture"),onBlurCapture:j(()=>o.current=!1,"onBlurCapture")}}j(Nn,"useFocusOutside");function yt(){const e=new CustomEvent(mt);document.dispatchEvent(e)}j(yt,"dispatchUpdate");function Mt(e,t,n,{discrete:o}){const a=n.originalEvent.target,s=new CustomEvent(e,{bubbles:!1,cancelable:!0,detail:n});t&&a.addEventListener(e,t,{once:!0}),o?En(a,s):a.dispatchEvent(s)}j(Mt,"handleAndDispatchCustomEvent");var Ss=Object.defineProperty,I=(e,t)=>Ss(e,"name",{value:t,configurable:!0}),it="focusScope.autoFocusOnMount",ct="focusScope.autoFocusOnUnmount",Gt={bubbles:!1,cancelable:!0},Cs=c.forwardRef(I(function(t,n){const{loop:o=!1,trapped:a=!1,branches:s,onMountAutoFocus:i,onUnmountAutoFocus:l,...h}=t,[d,p]=c.useState(null),r=Re(i),f=Re(l),w=c.useRef(null),g=Ae(n,p),v=c.useRef(s);c.useEffect(()=>{v.current=s});const k=c.useCallback(b=>{var E;return b?d!=null&&d.contains(b)?!0:!!((E=v.current)!=null&&E.some(_=>_.contains(b))):!1},[d]),y=c.useRef({paused:!1,pause(){this.paused=!0},resume(){this.paused=!1}}).current;c.useEffect(()=>{if(a){let b=function(M){if(y.paused||!d)return;const O=M.target;k(O)?w.current=O:ue(w.current,{select:!0})},E=function(M){if(y.paused||!d)return;const O=M.relatedTarget;O!==null&&(k(O)||ue(w.current,{select:!0}))},_=function(M){if(document.activeElement===document.body)for(const F of M)F.removedNodes.length>0&&ue(d)};I(b,"handleFocusIn"),I(E,"handleFocusOut"),I(_,"handleMutations"),document.addEventListener("focusin",b),document.addEventListener("focusout",E);const N=new MutationObserver(_);return d&&N.observe(d,{childList:!0,subtree:!0}),()=>{document.removeEventListener("focusin",b),document.removeEventListener("focusout",E),N.disconnect()}}},[a,d,y.paused,k]),c.useEffect(()=>{if(d){Qt.add(y);const b=document.activeElement;if(!d.contains(b)){const _=new CustomEvent(it,Gt);d.addEventListener(it,r),d.dispatchEvent(_),_.defaultPrevented||(Tn(Ln(St(d)),{select:!0}),document.activeElement===b&&ue(d))}return()=>{d.removeEventListener(it,r);const _=d.ownerDocument,N=CustomEvent;setTimeout(()=>{const M=new N(ct,Gt);d.addEventListener(ct,f),d.dispatchEvent(M),M.defaultPrevented||ue(b??_.body,{select:!0}),d.removeEventListener(ct,f),Qt.remove(y)},0)}}},[d,r,f,y]);const S=c.useCallback(b=>{if(!o&&!a||y.paused)return;const E=b.key==="Tab"&&!b.altKey&&!b.ctrlKey&&!b.metaKey,_=document.activeElement;if(E&&_){const N=b.currentTarget,[M,O]=An(N);M&&O?!b.shiftKey&&_===O?(b.preventDefault(),o&&ue(M,{select:!0})):b.shiftKey&&_===M&&(b.preventDefault(),o&&ue(O,{select:!0})):_===N&&b.preventDefault()}},[o,a,y.paused]);return R.jsx(ke.div,{tabIndex:-1,...h,ref:g,onKeyDown:S})},"FocusScope")),Dn=c.createContext(null);function Rn({registry:e,children:t}){return e?R.jsx(Dn.Provider,{value:e,children:t}):t}I(Rn,"FocusScopeBranchProvider");function Pn(){const[e,t]=c.useState([]),n=c.useMemo(()=>({add:I(o=>t(a=>a.includes(o)?a:[...a,o]),"add"),remove:I(o=>t(a=>a.filter(s=>s!==o)),"remove")}),[]);return{nodes:e,registry:n}}I(Pn,"useFocusScopeBranchRegistry");function Ns(e){const t=c.useContext(Dn);c.useEffect(()=>{if(!(!e||!t))return t.add(e),()=>t.remove(e)},[e,t])}I(Ns,"useFocusScopeBranch");function Tn(e,{select:t=!1}={}){const n=document.activeElement;for(const o of e)if(ue(o,{select:t}),document.activeElement!==n)return}I(Tn,"focusFirst");function An(e){const t=St(e),n=vt(t,e),o=vt(t.reverse(),e);return[n,o]}I(An,"getTabbableEdges");function St(e){const t=[],o=e.ownerDocument.createTreeWalker(e,NodeFilter.SHOW_ELEMENT,{acceptNode:I(a=>{const s=a.tagName==="INPUT"&&a.type==="hidden";return a.disabled||a.hidden||s?NodeFilter.FILTER_SKIP:a.tabIndex>=0?NodeFilter.FILTER_ACCEPT:NodeFilter.FILTER_SKIP},"acceptNode")});for(;o.nextNode();)t.push(o.currentNode);return t}I(St,"getTabbableCandidates");function vt(e,t){const n=typeof t.checkVisibility=="function"&&t.checkVisibility({checkVisibilityCSS:!0});for(const o of e)if(!(n?!o.checkVisibility({checkVisibilityCSS:!0}):On(o,{upTo:t})))return o}I(vt,"findVisible");function On(e,{upTo:t}){if(getComputedStyle(e).visibility==="hidden")return!0;for(;e;){if(t!==void 0&&e===t)return!1;if(getComputedStyle(e).display==="none")return!0;e=e.parentElement}return!1}I(On,"isHidden");function $n(e){return e.tagName==="INPUT"&&typeof e.select=="function"}I($n,"isSelectableInput");function ue(e,{select:t=!1}={}){if(e&&e.focus){const o=(e.ownerDocument??document).activeElement;e.focus({preventScroll:!0}),e!==o&&$n(e)&&t&&e.select()}}I(ue,"focus");var Qt=In();function In(){let e=[];return{add(t){const n=e[0];t!==n&&(n==null||n.pause()),e=gt(e,t),e.unshift(t)},remove(t){var n;e=gt(e,t),(n=e[0])==null||n.resume()}}}I(In,"createFocusScopesStack");function gt(e,t){const n=[...e],o=n.indexOf(t);return o!==-1&&n.splice(o,1),n}I(gt,"arrayRemove");function Ln(e){return e.filter(t=>t.tagName!=="A")}I(Ln,"removeLinks");var Ds=Object.defineProperty,Rs=(e,t)=>Ds(e,"name",{value:t,configurable:!0}),Ps=c.forwardRef(Rs(function(t,n){var h;const{container:o,...a}=t,[s,i]=c.useState(!1);fe(()=>i(!0),[]);const l=o||s&&((h=globalThis==null?void 0:globalThis.document)==null?void 0:h.body);return l?rn.createPortal(R.jsx(ke.div,{...a,ref:n}),l):null},"Portal")),Ts=Object.defineProperty,he=(e,t)=>Ts(e,"name",{value:t,configurable:!0});function jn(e,t){return c.useReducer((n,o)=>t[n][o]??n,e)}he(jn,"useStateMachine");var Ct=he(e=>{const{present:t,children:n}=e,o=Fn(t),a=typeof n=="function"?n({present:o.isPresent}):c.Children.only(n),s=zn(o.ref,Bn(a));return typeof n=="function"||o.isPresent?c.cloneElement(a,{ref:s}):null},"Presence");function Fn(e){const[t,n]=c.useState(),o=c.useRef(null),a=c.useRef(e),s=c.useRef("none"),i=c.useRef(void 0),l=e?"mounted":"unmounted",[h,d]=jn(l,{mounted:{UNMOUNT:"unmounted",ANIMATION_OUT:"unmountSuspended"},unmountSuspended:{MOUNT:"mounted",ANIMATION_END:"unmounted"},unmounted:{MOUNT:"mounted"}});return c.useEffect(()=>{h==="mounted"?(s.current=i.current??Ne(o.current),i.current=void 0):s.current="none"},[h]),fe(()=>{const p=o.current,r=a.current;if(r!==e){const w=s.current,g=Ne(p);e?(i.current=g,d("MOUNT")):g==="none"||(p==null?void 0:p.display)==="none"?d("UNMOUNT"):d(r&&w!==g?"ANIMATION_OUT":"UNMOUNT"),a.current=e}},[e,d]),fe(()=>{if(t){let p;const r=t.ownerDocument.defaultView??window,f=he(g=>{const k=Ne(o.current).includes(CSS.escape(g.animationName));if(g.target===t&&k&&(d("ANIMATION_END"),!a.current)){const y=t.style.animationFillMode;t.style.animationFillMode="forwards",p=r.setTimeout(()=>{t.style.animationFillMode==="forwards"&&(t.style.animationFillMode=y)})}},"handleAnimationEnd"),w=he(g=>{g.target===t&&(s.current=Ne(o.current))},"handleAnimationStart");return t.addEventListener("animationstart",w),t.addEventListener("animationcancel",f),t.addEventListener("animationend",f),()=>{r.clearTimeout(p),t.removeEventListener("animationstart",w),t.removeEventListener("animationcancel",f),t.removeEventListener("animationend",f)}}else d("ANIMATION_END")},[t,d]),{isPresent:["mounted","unmountSuspended"].includes(h),ref:c.useCallback(p=>{if(p){const r=getComputedStyle(p);o.current=r,i.current=Ne(r)}else o.current=null;n(p)},[])}}he(Fn,"usePresence");function bt(e,t){if(typeof e=="function")return e(t);e!=null&&(e.current=t)}he(bt,"setRef");function zn(...e){const t=c.useRef(e);return t.current=e,c.useCallback(n=>{const o=t.current;let a=!1;const s=o.map(i=>{const l=bt(i,n);return!a&&typeof l=="function"&&(a=!0),l});if(a)return()=>{for(let i=0;i<s.length;i++){const l=s[i];typeof l=="function"?l():bt(o[i],null)}}},[])}he(zn,"useStableComposedRefs");function Ne(e){return(e==null?void 0:e.animationName)||"none"}he(Ne,"getAnimationName");function Bn(e){var o,a;let t=(o=Object.getOwnPropertyDescriptor(e.props,"ref"))==null?void 0:o.get,n=t&&"isReactWarning"in t&&t.isReactWarning;return n?e.ref:(t=(a=Object.getOwnPropertyDescriptor(e,"ref"))==null?void 0:a.get,n=t&&"isReactWarning"in t&&t.isReactWarning,n?e.props.ref:e.props.ref||e.ref)}he(Bn,"getElementRef");var As=Object.defineProperty,Nt=(e,t)=>As(e,"name",{value:t,configurable:!0}),Ue=0,re=null;function Os(e){return Dt(),e.children}Nt(Os,"FocusGuards");function Dt(){c.useEffect(()=>{re||(re={start:kt(),end:kt()});const{start:e,end:t}=re;return document.body.firstElementChild!==e&&document.body.insertAdjacentElement("afterbegin",e),document.body.lastElementChild!==t&&document.body.insertAdjacentElement("beforeend",t),Ue++,()=>{Ue===1&&(re==null||re.start.remove(),re==null||re.end.remove(),re=null),Ue=Math.max(0,Ue-1)}},[])}Nt(Dt,"useFocusGuards");function kt(){const e=document.createElement("span");return e.setAttribute("data-radix-focus-guard",""),e.tabIndex=0,e.style.outline="none",e.style.opacity="0",e.style.position="fixed",e.style.pointerEvents="none",e}Nt(kt,"createFocusGuard");var ae=function(){return ae=Object.assign||function(t){for(var n,o=1,a=arguments.length;o<a;o++){n=arguments[o];for(var s in n)Object.prototype.hasOwnProperty.call(n,s)&&(t[s]=n[s])}return t},ae.apply(this,arguments)};function Vn(e,t){var n={};for(var o in e)Object.prototype.hasOwnProperty.call(e,o)&&t.indexOf(o)<0&&(n[o]=e[o]);if(e!=null&&typeof Object.getOwnPropertySymbols=="function")for(var a=0,o=Object.getOwnPropertySymbols(e);a<o.length;a++)t.indexOf(o[a])<0&&Object.prototype.propertyIsEnumerable.call(e,o[a])&&(n[o[a]]=e[o[a]]);return n}function $s(e,t,n){if(n||arguments.length===2)for(var o=0,a=t.length,s;o<a;o++)(s||!(o in t))&&(s||(s=Array.prototype.slice.call(t,0,o)),s[o]=t[o]);return e.concat(s||Array.prototype.slice.call(t))}var Ge="right-scroll-bar-position",Qe="width-before-scroll-bar",Is="with-scroll-bars-hidden",Ls="--removed-body-scroll-bar-size";function lt(e,t){return typeof e=="function"?e(t):e&&(e.current=t),e}function js(e,t){var n=c.useState(function(){return{value:e,callback:t,facade:{get current(){return n.value},set current(o){var a=n.value;a!==o&&(n.value=o,n.callback(o,a))}}}})[0];return n.callback=t,n.facade}var Fs=typeof window<"u"?c.useLayoutEffect:c.useEffect,Jt=new WeakMap;function zs(e,t){var n=js(null,function(o){return e.forEach(function(a){return lt(a,o)})});return Fs(function(){var o=Jt.get(n);if(o){var a=new Set(o),s=new Set(e),i=n.current;a.forEach(function(l){s.has(l)||lt(l,null)}),s.forEach(function(l){a.has(l)||lt(l,i)})}Jt.set(n,e)},[e]),n}function Bs(e){return e}function Vs(e,t){t===void 0&&(t=Bs);var n=[],o=!1,a={read:function(){if(o)throw new Error("Sidecar: could not `read` from an `assigned` medium. `read` could be used only with `useMedium`.");return n.length?n[n.length-1]:e},useMedium:function(s){var i=t(s,o);return n.push(i),function(){n=n.filter(function(l){return l!==i})}},assignSyncMedium:function(s){for(o=!0;n.length;){var i=n;n=[],i.forEach(s)}n={push:function(l){return s(l)},filter:function(){return n}}},assignMedium:function(s){o=!0;var i=[];if(n.length){var l=n;n=[],l.forEach(s),i=n}var h=function(){var p=i;i=[],p.forEach(s)},d=function(){return Promise.resolve().then(h)};d(),n={push:function(p){i.push(p),d()},filter:function(p){return i=i.filter(p),n}}}};return a}function Hs(e){e===void 0&&(e={});var t=Vs(null);return t.options=ae({async:!0,ssr:!1},e),t}var Hn=function(e){var t=e.sideCar,n=Vn(e,["sideCar"]);if(!t)throw new Error("Sidecar: please provide `sideCar` property to import the right car");var o=t.read();if(!o)throw new Error("Sidecar medium not found");return c.createElement(o,ae({},n))};Hn.isSideCarExport=!0;function qs(e,t){return e.useMedium(t),Hn}var qn=Hs(),dt=function(){},tt=c.forwardRef(function(e,t){var n=c.useRef(null),o=c.useState({onScrollCapture:dt,onWheelCapture:dt,onTouchMoveCapture:dt}),a=o[0],s=o[1],i=e.forwardProps,l=e.children,h=e.className,d=e.removeScrollBar,p=e.enabled,r=e.shards,f=e.sideCar,w=e.noRelative,g=e.noIsolation,v=e.inert,k=e.allowPinchZoom,y=e.as,S=y===void 0?"div":y,b=e.gapMode,E=Vn(e,["forwardProps","children","className","removeScrollBar","enabled","shards","sideCar","noRelative","noIsolation","inert","allowPinchZoom","as","gapMode"]),_=f,N=zs([n,t]),M=ae(ae({},E),a);return c.createElement(c.Fragment,null,p&&c.createElement(_,{sideCar:qn,removeScrollBar:d,shards:r,noRelative:w,noIsolation:g,inert:v,setCallbacks:s,allowPinchZoom:!!k,lockRef:n,gapMode:b}),i?c.cloneElement(c.Children.only(l),ae(ae({},M),{ref:N})):c.createElement(S,ae({},M,{className:h,ref:N}),l))});tt.defaultProps={enabled:!0,removeScrollBar:!0,inert:!1};tt.classNames={fullWidth:Qe,zeroRight:Ge};var Us=function(){if(typeof __webpack_nonce__<"u")return __webpack_nonce__};function Ws(){if(!document)return null;var e=document.createElement("style");e.type="text/css";var t=Us();return t&&e.setAttribute("nonce",t),e}function Ys(e,t){e.styleSheet?e.styleSheet.cssText=t:e.appendChild(document.createTextNode(t))}function Zs(e){var t=document.head||document.getElementsByTagName("head")[0];t.appendChild(e)}var Xs=function(){var e=0,t=null;return{add:function(n){e==0&&(t=Ws())&&(Ys(t,n),Zs(t)),e++},remove:function(){e--,!e&&t&&(t.parentNode&&t.parentNode.removeChild(t),t=null)}}},Ks=function(){var e=Xs();return function(t,n){c.useEffect(function(){return e.add(t),function(){e.remove()}},[t&&n])}},Un=function(){var e=Ks(),t=function(n){var o=n.styles,a=n.dynamic;return e(o,a),null};return t},Gs={left:0,top:0,right:0,gap:0},ut=function(e){return parseInt(e||"",10)||0},Qs=function(e){var t=window.getComputedStyle(document.body),n=t[e==="padding"?"paddingLeft":"marginLeft"],o=t[e==="padding"?"paddingTop":"marginTop"],a=t[e==="padding"?"paddingRight":"marginRight"];return[ut(n),ut(o),ut(a)]},Js=function(e){if(e===void 0&&(e="margin"),typeof window>"u")return Gs;var t=Qs(e),n=document.documentElement.clientWidth,o=window.innerWidth;return{left:t[0],top:t[1],right:t[2],gap:Math.max(0,o-n+t[2]-t[0])}},ei=Un(),De="data-scroll-locked",ti=function(e,t,n,o){var a=e.left,s=e.top,i=e.right,l=e.gap;return n===void 0&&(n="margin"),`
  .`.concat(Is,` {
   overflow: hidden `).concat(o,`;
   padding-right: `).concat(l,"px ").concat(o,`;
  }
  body[`).concat(De,`] {
    overflow: hidden `).concat(o,`;
    overscroll-behavior: contain;
    `).concat([t&&"position: relative ".concat(o,";"),n==="margin"&&`
    padding-left: `.concat(a,`px;
    padding-top: `).concat(s,`px;
    padding-right: `).concat(i,`px;
    margin-left:0;
    margin-top:0;
    margin-right: `).concat(l,"px ").concat(o,`;
    `),n==="padding"&&"padding-right: ".concat(l,"px ").concat(o,";")].filter(Boolean).join(""),`
  }
  
  .`).concat(Ge,` {
    right: `).concat(l,"px ").concat(o,`;
  }
  
  .`).concat(Qe,` {
    margin-right: `).concat(l,"px ").concat(o,`;
  }
  
  .`).concat(Ge," .").concat(Ge,` {
    right: 0 `).concat(o,`;
  }
  
  .`).concat(Qe," .").concat(Qe,` {
    margin-right: 0 `).concat(o,`;
  }
  
  body[`).concat(De,`] {
    `).concat(Ls,": ").concat(l,`px;
  }
`)},en=function(){var e=parseInt(document.body.getAttribute(De)||"0",10);return isFinite(e)?e:0},ni=function(){c.useEffect(function(){return document.body.setAttribute(De,(en()+1).toString()),function(){var e=en()-1;e<=0?document.body.removeAttribute(De):document.body.setAttribute(De,e.toString())}},[])},oi=function(e){var t=e.noRelative,n=e.noImportant,o=e.gapMode,a=o===void 0?"margin":o;ni();var s=c.useMemo(function(){return Js(a)},[a]);return c.createElement(ei,{styles:ti(s,!t,a,n?"":"!important")})},wt=!1;if(typeof window<"u")try{var We=Object.defineProperty({},"passive",{get:function(){return wt=!0,!0}});window.addEventListener("test",We,We),window.removeEventListener("test",We,We)}catch{wt=!1}var Me=wt?{passive:!1}:!1,ri=function(e){return e.tagName==="TEXTAREA"},Wn=function(e,t){if(!(e instanceof Element))return!1;var n=window.getComputedStyle(e);return n[t]!=="hidden"&&!(n.overflowY===n.overflowX&&!ri(e)&&n[t]==="visible")},ai=function(e){return Wn(e,"overflowY")},si=function(e){return Wn(e,"overflowX")},tn=function(e,t){var n=t.ownerDocument,o=t;do{typeof ShadowRoot<"u"&&o instanceof ShadowRoot&&(o=o.host);var a=Yn(e,o);if(a){var s=Zn(e,o),i=s[1],l=s[2];if(i>l)return!0}o=o.parentNode}while(o&&o!==n.body);return!1},ii=function(e){var t=e.scrollTop,n=e.scrollHeight,o=e.clientHeight;return[t,n,o]},ci=function(e){var t=e.scrollLeft,n=e.scrollWidth,o=e.clientWidth;return[t,n,o]},Yn=function(e,t){return e==="v"?ai(t):si(t)},Zn=function(e,t){return e==="v"?ii(t):ci(t)},li=function(e,t){return e==="h"&&t==="rtl"?-1:1},di=function(e,t,n,o,a){var s=li(e,window.getComputedStyle(t).direction),i=s*o,l=n.target,h=t.contains(l),d=!1,p=i>0,r=0,f=0;do{if(!l)break;var w=Zn(e,l),g=w[0],v=w[1],k=w[2],y=v-k-s*g;(g||y)&&Yn(e,l)&&(r+=y,f+=g);var S=l.parentNode;l=S&&S.nodeType===Node.DOCUMENT_FRAGMENT_NODE?S.host:S}while(!h&&l!==document.body||h&&(t.contains(l)||t===l));return(p&&Math.abs(r)<1||!p&&Math.abs(f)<1)&&(d=!0),d},Ye=function(e){return"changedTouches"in e?[e.changedTouches[0].clientX,e.changedTouches[0].clientY]:[0,0]},nn=function(e){return[e.deltaX,e.deltaY]},on=function(e){return e&&"current"in e?e.current:e},ui=function(e,t){return e[0]===t[0]&&e[1]===t[1]},fi=function(e){return`
  .block-interactivity-`.concat(e,` {pointer-events: none;}
  .allow-interactivity-`).concat(e,` {pointer-events: all;}
`)},hi=0,Se=[];function pi(e){var t=c.useRef([]),n=c.useRef([0,0]),o=c.useRef(),a=c.useState(hi++)[0],s=c.useState(Un)[0],i=c.useRef(e);c.useEffect(function(){i.current=e},[e]),c.useEffect(function(){if(e.inert){document.body.classList.add("block-interactivity-".concat(a));var v=$s([e.lockRef.current],(e.shards||[]).map(on),!0).filter(Boolean);return v.forEach(function(k){return k.classList.add("allow-interactivity-".concat(a))}),function(){document.body.classList.remove("block-interactivity-".concat(a)),v.forEach(function(k){return k.classList.remove("allow-interactivity-".concat(a))})}}},[e.inert,e.lockRef.current,e.shards]);var l=c.useCallback(function(v,k){if("touches"in v&&v.touches.length===2||v.type==="wheel"&&v.ctrlKey)return!i.current.allowPinchZoom;var y=Ye(v),S=n.current,b="deltaX"in v?v.deltaX:S[0]-y[0],E="deltaY"in v?v.deltaY:S[1]-y[1],_,N=v.target,M=Math.abs(b)>Math.abs(E)?"h":"v";if("touches"in v&&M==="h"&&N.type==="range")return!1;var O=window.getSelection(),F=O&&O.anchorNode,pe=F?F===N||F.contains(N):!1;if(pe)return!1;var U=tn(M,N);if(!U)return!0;if(U?_=M:(_=M==="v"?"h":"v",U=tn(M,N)),!U)return!1;if(!o.current&&"changedTouches"in v&&(b||E)&&(o.current=_),!_)return!0;var D=o.current||_;return di(D,k,v,D==="h"?b:E)},[]),h=c.useCallback(function(v){var k=v;if(!(!Se.length||Se[Se.length-1]!==s)){var y="deltaY"in k?nn(k):Ye(k),S=t.current.filter(function(_){return _.name===k.type&&(_.target===k.target||k.target===_.shadowParent)&&ui(_.delta,y)})[0];if(S&&S.should){k.cancelable&&k.preventDefault();return}if(!S){var b=(i.current.shards||[]).map(on).filter(Boolean).filter(function(_){return _.contains(k.target)}),E=b.length>0?l(k,b[0]):!i.current.noIsolation;E&&k.cancelable&&k.preventDefault()}}},[]),d=c.useCallback(function(v,k,y,S){var b={name:v,delta:k,target:y,should:S,shadowParent:mi(y)};t.current.push(b),setTimeout(function(){t.current=t.current.filter(function(E){return E!==b})},1)},[]),p=c.useCallback(function(v){n.current=Ye(v),o.current=void 0},[]),r=c.useCallback(function(v){d(v.type,nn(v),v.target,l(v,e.lockRef.current))},[]),f=c.useCallback(function(v){d(v.type,Ye(v),v.target,l(v,e.lockRef.current))},[]);c.useEffect(function(){return Se.push(s),e.setCallbacks({onScrollCapture:r,onWheelCapture:r,onTouchMoveCapture:f}),document.addEventListener("wheel",h,Me),document.addEventListener("touchmove",h,Me),document.addEventListener("touchstart",p,Me),function(){Se=Se.filter(function(v){return v!==s}),document.removeEventListener("wheel",h,Me),document.removeEventListener("touchmove",h,Me),document.removeEventListener("touchstart",p,Me)}},[]);var w=e.removeScrollBar,g=e.inert;return c.createElement(c.Fragment,null,g?c.createElement(s,{styles:fi(a)}):null,w?c.createElement(oi,{noRelative:e.noRelative,gapMode:e.gapMode}):null)}function mi(e){for(var t=null;e!==null;)e instanceof ShadowRoot&&(t=e.host,e=e.host),e=e.parentNode;return t}const yi=qs(qn,pi);var Xn=c.forwardRef(function(e,t){return c.createElement(tt,ae({},e,{ref:t,sideCar:yi}))});Xn.classNames=tt.classNames;var vi=function(e){if(typeof document>"u")return null;var t=Array.isArray(e)?e[0]:e;return t.ownerDocument.body},Ce=new WeakMap,Ze=new WeakMap,Xe={},ft=0,Kn=function(e){return e&&(e.host||Kn(e.parentNode))},gi=function(e,t){return t.map(function(n){if(e.contains(n))return n;var o=Kn(n);return o&&e.contains(o)?o:(console.error("aria-hidden",n,"in not contained inside",e,". Doing nothing"),null)}).filter(function(n){return!!n})},bi=function(e,t,n,o){var a=gi(t,Array.isArray(e)?e:[e]);Xe[n]||(Xe[n]=new WeakMap);var s=Xe[n],i=[],l=new Set,h=new Set(a),d=function(r){!r||l.has(r)||(l.add(r),d(r.parentNode))};a.forEach(d);var p=function(r){!r||h.has(r)||Array.prototype.forEach.call(r.children,function(f){if(l.has(f))p(f);else try{var w=f.getAttribute(o),g=w!==null&&w!=="false",v=(Ce.get(f)||0)+1,k=(s.get(f)||0)+1;Ce.set(f,v),s.set(f,k),i.push(f),v===1&&g&&Ze.set(f,!0),k===1&&f.setAttribute(n,"true"),g||f.setAttribute(o,"true")}catch(y){console.error("aria-hidden: cannot operate on ",f,y)}})};return p(t),l.clear(),ft++,function(){i.forEach(function(r){var f=Ce.get(r)-1,w=s.get(r)-1;Ce.set(r,f),s.set(r,w),f||(Ze.has(r)||r.removeAttribute(o),Ze.delete(r)),w||r.removeAttribute(n)}),ft--,ft||(Ce=new WeakMap,Ce=new WeakMap,Ze=new WeakMap,Xe={})}},ki=function(e,t,n){n===void 0&&(n="data-aria-hidden");var o=Array.from(Array.isArray(e)?e:[e]),a=vi(e);return a?(o.push.apply(o,Array.from(a.querySelectorAll("[aria-live], script"))),bi(o,a,n,"aria-hidden")):function(){return null}},wi=Object.defineProperty,Z=(e,t)=>wi(e,"name",{value:t,configurable:!0}),Rt="Dialog",[Gn,Il]=un(Rt),[xi,se]=Gn(Rt),Ll=Z(e=>{const{__scopeDialog:t,children:n,open:o,defaultOpen:a,onOpenChange:s,modal:i=!0}=e,l=c.useRef(null),h=c.useRef(null),{nodes:d,registry:p}=Pn(),[r,f]=pn({prop:o,defaultProp:a??!1,onChange:s,caller:Rt}),[w,g]=c.useState(0),[v,k]=c.useState(0);return R.jsx(xi,{scope:t,triggerRef:l,contentRef:h,contentId:Ke(),titleId:Ke(),descriptionId:Ke(),titlePresent:w>0,descriptionPresent:v>0,setTitleCount:g,setDescriptionCount:k,open:r,onOpenChange:f,onOpenToggle:c.useCallback(()=>f(y=>!y),[f]),modal:i,branchNodes:d,branchRegistry:p,children:n})},"Dialog"),Qn="DialogPortal",[_i,Jn]=Gn(Qn,{forceMount:void 0}),jl=Z(e=>{const{__scopeDialog:t,forceMount:n,children:o,container:a}=e,s=se(Qn,t);return R.jsx(_i,{scope:t,forceMount:n,children:c.Children.map(o,i=>R.jsx(Ct,{present:n||s.open,children:R.jsx(Ps,{asChild:!0,container:a,children:i})}))})},"DialogPortal"),xt="DialogOverlay",Fl=c.forwardRef(Z(function(t,n){const o=Jn(xt,t.__scopeDialog),{forceMount:a=o.forceMount,...s}=t,i=se(xt,t.__scopeDialog);return i.modal?R.jsx(Ct,{present:a||i.open,children:R.jsx(Mi,{...s,ref:n})}):null},"DialogOverlay")),Ei=et("DialogOverlay.RemoveScroll"),Mi=c.forwardRef(Z(function(t,n){const{__scopeDialog:o,...a}=t,s=se(xt,o),i=Sn(),l=Ae(n,i);return R.jsx(Xn,{as:Ei,allowPinchZoom:!0,shards:c.useMemo(()=>[s.contentRef,...s.branchNodes.map(h=>({current:h}))],[s.contentRef,s.branchNodes]),children:R.jsx(ke.div,{"data-state":Pt(s.open),...a,ref:l,style:{pointerEvents:"auto",...a.style}})})},"DialogOverlayImpl")),ze="DialogContent",zl=c.forwardRef(Z(function(t,n){const o=Jn(ze,t.__scopeDialog),{forceMount:a=o.forceMount,...s}=t,i=se(ze,t.__scopeDialog);return R.jsx(Ct,{present:a||i.open,children:i.modal?R.jsx(Si,{...s,ref:n}):R.jsx(Ci,{...s,ref:n})})},"DialogContent")),Si=c.forwardRef(Z(function(t,n){const o=se(ze,t.__scopeDialog),a=c.useRef(null),s=Ae(n,o.contentRef,a);return c.useEffect(()=>{const i=a.current;if(i)return ki(i)},[]),R.jsx(eo,{...t,ref:s,trapFocus:o.open,disableOutsidePointerEvents:o.open,onCloseAutoFocus:ge(t.onCloseAutoFocus,i=>{var l;i.preventDefault(),(l=o.triggerRef.current)==null||l.focus()}),onPointerDownOutside:ge(t.onPointerDownOutside,i=>{const l=i.detail.originalEvent,h=l.button===0&&l.ctrlKey===!0;(l.button===2||h)&&i.preventDefault()}),onFocusOutside:ge(t.onFocusOutside,i=>i.preventDefault())})},"DialogContentModal")),Ci=c.forwardRef(Z(function(t,n){const o=se(ze,t.__scopeDialog),a=c.useRef(!1),s=c.useRef(!1);return R.jsx(eo,{...t,ref:n,trapFocus:!1,disableOutsidePointerEvents:!1,onCloseAutoFocus:i=>{var l,h;(l=t.onCloseAutoFocus)==null||l.call(t,i),i.defaultPrevented||(a.current||(h=o.triggerRef.current)==null||h.focus(),i.preventDefault()),a.current=!1,s.current=!1},onInteractOutside:i=>{var d,p;(d=t.onInteractOutside)==null||d.call(t,i),i.defaultPrevented||(a.current=!0,i.detail.originalEvent.type==="pointerdown"&&(s.current=!0));const l=i.target;((p=o.triggerRef.current)==null?void 0:p.contains(l))&&i.preventDefault(),i.detail.originalEvent.type==="focusin"&&s.current&&i.preventDefault()}})},"DialogContentNonModal")),eo=c.forwardRef(Z(function(t,n){const{__scopeDialog:o,trapFocus:a,onOpenAutoFocus:s,onCloseAutoFocus:i,"aria-describedby":l,children:h,...d}=t,p=se(ze,o);return Dt(),R.jsx(Rn,{registry:p.branchRegistry,children:R.jsx(Cs,{asChild:!0,loop:!0,trapped:a,branches:p.branchNodes,onMountAutoFocus:s,onUnmountAutoFocus:i,children:R.jsx(Es,{role:"dialog",id:p.contentId,"aria-labelledby":p.titlePresent?p.titleId:void 0,"aria-describedby":p.descriptionPresent?to(l,p.descriptionId):l,"data-state":Pt(p.open),...d,ref:n,deferPointerDownOutside:!0,onDismiss:()=>p.onOpenChange(!1),children:h})})})},"DialogContentImpl")),Bl=c.forwardRef(Z(function(t,n){const{__scopeDialog:o,...a}=t,s=se("DialogTitle",o),{setTitleCount:i}=s;return fe(()=>(i(l=>l+1),()=>i(l=>l-1)),[i]),R.jsx(ke.h2,{id:s.titleId,...a,ref:n})},"DialogTitle")),Vl=c.forwardRef(Z(function(t,n){const{__scopeDialog:o,...a}=t,s=se("DialogDescription",o),{setDescriptionCount:i}=s;return fe(()=>(i(l=>l+1),()=>i(l=>l-1)),[i]),R.jsx(ke.p,{id:s.descriptionId,...a,ref:n})},"DialogDescription")),Ni="DialogClose",Hl=c.forwardRef(Z(function(t,n){const{__scopeDialog:o,...a}=t,s=se(Ni,o);return R.jsx(ke.button,{type:"button",...a,ref:n,onClick:ge(t.onClick,()=>s.onOpenChange(!1))})},"DialogClose"));function to(...e){const t=new Set;for(const n of e)if(typeof n=="string")for(const o of String(n).trim().split(/\s+/))o&&t.add(o);return t.size>0?Array.from(t).join(" "):void 0}Z(to,"concatAriaDescribedby");function Pt(e){return e?"open":"closed"}Z(Pt,"getState");export{Yc as $,Ml as A,$i as B,Xi as C,Ll as D,hc as E,_c as F,Cc as G,zi as H,Tc as I,Qi as J,mc as K,Bc as L,Cl as M,Qc as N,Zc as O,Kc as P,Wc as Q,Gc as R,$l as S,wl as T,zc as U,El as V,Pc as W,Tl as X,Zi as Y,Ol as Z,Hc as _,jl as a,ec as a$,fl as a0,Oc as a1,il as a2,rc as a3,Li as a4,pl as a5,Xc as a6,Hi as a7,al as a8,Ii as a9,Dl as aA,Ic as aB,tl as aC,Rc as aD,bl as aE,_l as aF,Vc as aG,Ai as aH,Fc as aI,Nc as aJ,Oi as aK,vc as aL,Mc as aM,jc as aN,Dc as aO,rl as aP,qi as aQ,wc as aR,nl as aS,Ti as aT,sc as aU,oc as aV,$c as aW,Yi as aX,ll as aY,kl as aZ,Fi as a_,ji as aa,sl as ab,dl as ac,kc as ad,ic as ae,Vi as af,nc as ag,Pl as ah,Al as ai,Ji as aj,Jc as ak,ac as al,Bi as am,gl as an,Sc as ao,Ui as ap,Ac as aq,Nl as ar,Lc as as,Sl as at,dc as au,Wi as av,fc as aw,yc as ax,Uc as ay,qc as az,Fl as b,xl as b0,Rl as b1,Pi as b2,zl as c,Bl as d,Vl as e,Hl as f,ul as g,hl as h,el as i,cl as j,ml as k,vl as l,bc as m,Gi as n,ol as o,yl as p,xc as q,Ec as r,pc as s,Ri as t,gc as u,tc as v,uc as w,Ki as x,cc as y,lc as z};
