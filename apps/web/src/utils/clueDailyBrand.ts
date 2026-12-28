import display from "../assets/brand/jcyc/Display.woff2?inline";
import labels from "../assets/brand/jcyc/Label.woff2?inline";
import logo from "../assets/brand/jcyc/official-logo.svg?raw";
import tokens from "../design-tokens.css?inline";

// Resolve the approved palette for clients that retain inline styles but discard CSS variables.
export function mailColor(token: string) {
  const value = tokens.match(new RegExp(`--${token}:\\s*([^;}]+)`))![1].trim();
  return value.replace(/^#([\da-f])([\da-f])([\da-f])$/i, "#$1$1$2$2$3$3");
}

const palette = ["flame", "onyx", "linen", "flame-wash", "warm-white", "warm-stone", "graphite", "sunset-amber"] as const;
export const ink = mailColor("jcyc-onyx");
export const paper = mailColor("jcyc-warm-white");
export const warm = mailColor("jcyc-linen");
export const wash = mailColor("jcyc-flame-wash");
export const accent = mailColor("jcyc-flame");
export const line = mailColor("jcyc-warm-stone");
export const graphite = mailColor("jcyc-graphite");
export const bodyFont = "'Microsoft YaHei UI','Microsoft YaHei','Source Han Sans CN',sans-serif";
const variables = `
  ${palette.map(name => "--" + name + ":" + mailColor("jcyc-" + name) + ";").join("")}
  --font-heading:"Smiley Sans","Microsoft YaHei",sans-serif;
  --font-body:"Microsoft YaHei UI","Microsoft YaHei","Source Han Sans CN",sans-serif;
  --font-strong:"Source Han Sans CN","Microsoft YaHei UI","Microsoft YaHei",sans-serif;
  --text-muted:color-mix(in srgb,var(--graphite) 72%,transparent);
  --page-bg:color-mix(in srgb,var(--warm-white) 78%,var(--flame-wash));
  --sunset-accent:linear-gradient(90deg,var(--flame),var(--sunset-amber));`;

// Chromium drops unrendered details during rich-text paste. Keep the closed
// content in layout only for the clipboard, without opening the disclosure.
export const activationClipboardStyles = `<style>
.dy149-area-fold:not([open])::details-content,.dy149-area-fold details:not([open])::details-content{
  content-visibility:visible;max-height:0;overflow:hidden;interactivity:inert
}
</style>`;

// The compact local font subsets cover the fixed headings and labels. Store and
// person names use the system CJK fallback, never a remote font request.
export const reportStyles = `
@font-face{font-family:"Smiley Sans";src:url("${display}") format("woff2");font-weight:400;font-display:swap}
@font-face{font-family:"Source Han Sans CN";src:url("${labels}") format("woff2");font-weight:500;font-display:swap}
.dy149{${variables}font-variant-numeric:tabular-nums;font-synthesis:none;letter-spacing:0;overflow-wrap:anywhere}
.dy149 *{box-sizing:border-box}
.dy149 .dy149-title,.dy149 .dy149-heading,.dy149 .metric b{font:400 42px/1.2 var(--font-heading)!important}
.dy149 .dy149-heading{font-size:26px!important}
.dy149 .metric b{font-size:32px!important}
.dy149 .metric strong,.dy149 th,.dy149 label,.dy149 .dy149-label{font:500 14px/1.55 var(--font-strong)}
.dy149 .metric span,.dy149 small,.dy149 .dy149-meta{font-size:13px;color:var(--text-muted)}
.dy149 a,.dy149 summary{cursor:pointer}
.dy149 a:hover,.dy149 summary:hover .dy149-disclosure{color:var(--flame)!important}
.dy149 :is(a,summary,input):focus-visible{outline:2px solid var(--flame);outline-offset:2px}
.dy149 .dy149-bar{background:var(--sunset-accent)!important}
.dy149 .table-wrap{overflow-x:auto}
.dy149 .comparison-table th{position:sticky;top:0;z-index:1}
.dy149 .comparison-table td{border-bottom:1px solid color-mix(in srgb,var(--warm-stone) 55%,transparent)}
.dy149 .dy149-area-fold,.dy149 .dy149-area-scroll{height:auto!important;min-height:0!important}
.dy149 .dy149-area-fold>summary{scroll-margin-block:calc(var(--dy149-top,0px) + 12px) calc(var(--dy149-bottom,0px) + 12px)}
.dy149 .dy149-area-fold>summary::marker{color:var(--flame)}
.dy149 .dy149-area-fold>summary::after{content:"展开";float:right;color:var(--graphite)}
.dy149 .dy149-area-fold[open]>summary::after{content:"收起"}
@media screen{
  .dy149 .dy149-area-fold[open]>.dy149-area-scroll{max-height:min(65vh,640px);overflow:auto}
  .dy149 .dy149-area-fold[open] .dy149-regions{overflow:visible!important}
  .dy149 .dy149-area-scroll .comparison-table th{top:0}
}
.dy149 .dy149-activation summary{list-style:none}
.dy149 .dy149-activation summary::-webkit-details-marker{display:none}
.dy149 .dy149-disclosure:before{content:"＋ ";color:var(--flame)}
.dy149 .dy149-activation details[open] .dy149-disclosure:before{content:"－ "}
.dy149 .dy149-activation details[open]>summary,.dy149 summary:hover,.dy149 .dy149-grid tbody tr:hover{background:var(--flame-wash)}
.dy149 .dy149-grid tbody tr[data-level] td:first-child{font:500 13px var(--font-strong)}
.dy149 .dy149-grid tbody td:nth-child(2){font-weight:500}
.dy149 .dy149-grid small{display:inline-block;font-size:12px;font-weight:400}
.dy149 .dy149-filters input{position:absolute;opacity:0;width:8px;height:8px;margin:16px 0 0;cursor:pointer;accent-color:var(--flame)}
.dy149 .dy149-filters label{display:inline-block;vertical-align:middle;cursor:pointer;line-height:34px;padding:0 10px;border:1px solid transparent;border-radius:6px;margin:2px 4px 2px 0;font-size:13px}
.dy149 .dy149-filters label:hover{border-color:var(--warm-stone);background:var(--warm-white)}
.dy149 .dy149-filters input:checked+label{background:var(--flame-wash);border-color:var(--flame);color:var(--onyx)}
.dy149 .dy149-filters input:focus-visible+label{outline:2px solid var(--flame);outline-offset:1px}
.dy149 .dy149-filters input:disabled+label{color:var(--text-muted);cursor:default}
.dy149 .dy149-filter-title{display:inline-block;width:84px;font:500 14px var(--font-strong)}
.dy149 [id],.dy149 th{scroll-margin-top:calc(var(--dy149-top,0px) + 12px)}
@media(min-width:1080px){
  .dy149 .table-wrap{overflow:visible!important}
  .dy149 .comparison-table th{top:var(--dy149-top,0px)}
}
@media(max-width:820px){
  .dy149 .dy149-title{font-size:32px!important}
  .dy149 .metric{width:50%!important;padding:12px!important}
  .dy149 .metric:nth-child(odd){border-left:none!important}
  .dy149 .metric:nth-child(n+3){border-top:1px solid var(--warm-stone)}
  .dy149 .dy149-filter-title{display:block;width:auto;margin:8px 0 4px}
  .dy149 .dy149-report-row{display:block!important;width:100%!important;border-left:0!important;padding:8px 0!important}
  .dy149 .dy149-regions table{min-width:0!important}
  .dy149 .dy149-regions thead{position:absolute;width:1px;height:1px;overflow:hidden;opacity:0;pointer-events:none}
  .dy149 .dy149-region{display:grid!important;grid-template-columns:repeat(3,minmax(0,1fr));padding:8px}
  .dy149 .dy149-region>span{width:auto!important;display:block!important;padding:4px!important}
  .dy149 .dy149-region>span:is(:first-child,:nth-child(2)){grid-column:span 2}
  .dy149 .dy149-region>span:nth-child(2){font-size:12px;color:var(--text-muted)}
  .dy149 .dy149-region>span:nth-child(3){grid-column:3;grid-row:1}
  .dy149 .dy149-region>span:nth-child(4):before{content:"已激活 / 总数"}
  .dy149 .dy149-region>span:nth-child(n+5){border-top:1px solid var(--warm-stone);text-align:left!important}
  .dy149 .dy149-region>span:nth-child(5):before{content:"未激活"}
  .dy149 .dy149-region>span:nth-child(6):before{content:"未激活店下发"}
  .dy149 .dy149-region>span:nth-child(7):before{content:"未激活店待办"}
  .dy149 .dy149-region>span:before{display:block;color:var(--text-muted);font-size:12px}
  .dy149 .dy149-activation details>div{padding:0 12px!important}
  .dy149 .dy149-detail{display:grid!important;grid-template-columns:1fr 1fr;gap:4px!important;padding:8px 0!important}
  .dy149 .dy149-detail span{width:auto!important;text-align:left!important}
  .dy149 .dy149-detail span:first-child{grid-column:1 / -1}
}
@media(max-width:520px){
  .dy149 .metric b{font-size:26px!important}
  .dy149 .dy149-heading{font-size:24px!important}
  .dy149 .dy149-jump{display:block!important;float:none!important;margin:12px 0 0!important}
  .dy149 .dy149-grid tbody td:first-child,.dy149 .dy149-grid th:first-child{position:sticky;left:0;background:var(--linen)}
}
@media print{.dy149 .table-wrap{overflow:visible!important}.dy149 .comparison-table th{position:static}}
`;

// Fixed bars belong to the standalone report. Never position content over the mail client's controls.
export function reportDocument(title: string, revision: number, day: string, html: string, checks: string) {
  const image = btoa(Array.from(new TextEncoder().encode(logo), c => String.fromCharCode(c)).join(""));
  return `<!doctype html><html lang="zh-CN" data-template="report"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; form-action 'none'">
<title>${title}</title>
<style>
:root{${variables}--dy149-top:56px;--dy149-bottom:42px;--chrome-bg:color-mix(in srgb,var(--linen) 96%,transparent)}
*{box-sizing:border-box}
body{margin:0;padding:var(--dy149-top) 0 var(--dy149-bottom);font:15px/1.65 var(--font-body);font-synthesis:none;color:var(--onyx);background:var(--page-bg)}
.report-chrome-inner,main{width:min(1120px,calc(100% - 40px));margin:auto}
.report-fixed-top,.report-fixed-bottom{position:fixed;inset-inline:0;z-index:5;background:var(--chrome-bg)}
.report-fixed-top{top:0;height:var(--dy149-top)}
.report-fixed-bottom{bottom:0;height:var(--dy149-bottom)}
.report-fixed-top:after,.report-fixed-bottom:before{content:"";position:absolute;inset-inline:0;height:1px;background:var(--sunset-accent)}
.report-fixed-top:after{bottom:0}
.report-chrome-inner{display:flex;align-items:center;justify-content:space-between;gap:12px;height:100%;font:500 14px var(--font-strong)}
.report-topbar-title{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.report-topbar-logo img{display:block;width:104px;height:auto}
.report-footer-item{color:var(--text-muted);font-size:12px}
.report-footer-value{color:var(--onyx);margin-left:8px}
.confidentiality .report-footer-value{color:var(--flame)}
main{padding:24px 0 48px}
article{min-width:0}
.dy149-review{font-size:13px;margin:0 0 18px;color:var(--graphite);overflow-wrap:anywhere}
.dy149-review summary{cursor:pointer}
.dy149-review ul{list-style:none;padding:0;max-height:240px;overflow:auto}
.dy149-review li{display:flex;justify-content:space-between;gap:12px;border-bottom:1px solid var(--warm-stone);padding:8px 0}
.dy149-review li b{flex-shrink:0}
#end{display:flex;flex-wrap:wrap;justify-content:space-between;font-size:13px;margin:18px 0}
#end a{color:var(--graphite)}
@media(max-width:820px){:root{--dy149-top:52px;--dy149-bottom:48px}}
@media(max-width:520px){.report-chrome-inner,main{width:calc(100% - 24px)}.report-topbar-logo img{width:88px}.report-footer-label{display:none}.report-footer-value{margin:0}}
@media print{.report-fixed-chrome,.dy149-review,#end{display:none}body{padding:0}}
</style></head><body id="top">
<div class="report-fixed-chrome" data-component="report-fixed-chrome">
  <div class="report-fixed-top" data-report-fixed-top role="banner"><div class="report-chrome-inner report-topbar">
    <div class="report-topbar-title" data-slot="fixed-title">抖音经营引擎 · 全国门店日报</div>
    <div class="report-topbar-logo" data-brand-logo><img src="data:image/svg+xml;base64,${image}" alt="精诚养车"></div>
  </div></div>
  <div class="report-fixed-bottom" data-report-fixed-bottom role="contentinfo"><div class="report-chrome-inner report-bottombar">
    <div class="report-footer-item confidentiality" data-confidentiality="internal"><span class="report-footer-label">密级</span><span class="report-footer-value" data-slot="confidentiality">内部</span></div>
    <div class="report-footer-item"><span class="report-footer-label">版本</span><span class="report-footer-value" data-slot="footer-version">V${revision}</span></div>
    <div class="report-footer-item"><span class="report-footer-label">发报日</span><time class="report-footer-value" data-slot="footer-time">${day}</time></div>
  </div></div>
</div>
<main><div class="dy149-review">${checks}</div><article>${html}</article>
<footer id="end"><span>正文结束 · 可用浏览器查找门店名称</span><a href="#top">回到顶部</a></footer></main></body></html>`;
}
