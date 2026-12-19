// The page's styles: the bridge app's base rules (its src/styles.js, the parts the page
// uses), the shared Setup frame (shared/styles.js, unchanged) and the page's own `np-` rules.
// Block and absolute layout only: QtWebKit 5.5 on the NAC.
import setup from './shared/styles';

const base = '.nac-app{position:absolute;top:0;right:0;bottom:0;left:0;' +
    'background:#0b141e;color:white;font:18px sans-serif;padding:8px 20px;box-sizing:border-box;' +
    'word-wrap:break-word;}' +
    '.nac-app .app-shell{position:relative;width:100%;height:100%;max-width:1200px;max-height:347px;margin:0 auto;}' +
    '.nac-app button{display:inline-block;vertical-align:middle;font:18px sans-serif;color:white;max-width:100%;' +
    'box-sizing:border-box;}' +
    '.nac-app pre{white-space:pre-wrap;word-wrap:break-word;font:13px monospace;line-height:1.35;color:#cfe0ee;' +
    'background:#1e2c39;border:1px solid #2c3e4f;border-radius:8px;padding:8px 12px;margin:0 0 10px;}';

// Use the documented content height even if the browser reports a full 720px
// canvas. The factory Exit and menu below the app are outside this layout.
const toolbox = `
.np .st-back{width:84px;padding-left:22px;}
.np .st-back:before{content:"Back";font-weight:bold;}
.np .st-back:after{left:15px;}
.np .st-acts button{font-weight:bold;}
.np .st-acts .np-icon{width:24px;height:24px;margin-right:8px;vertical-align:middle;}
.np .np-accent{stroke:#4aa3f0;}
.np .st-refresh .st-i-refresh{stroke:#4aa3f0;}
.np .np-tiles{position:absolute;top:2px;bottom:6px;left:0;right:0;}
.np .np-tile,.np .np-visual{background:#132231;background-image:linear-gradient(125deg,#192c3d,#101c28);
    border:1px solid #304658;border-radius:10px;}
.np .np-tile{position:absolute;width:32.34%;height:48%;padding:4px 8px;}
.np .np-tile:active,.np .st-item:active,.np .st-tap:active{background:#24435f;border-color:#4aa3f0;}
.np .np-tile .np-icon{width:54px;height:54px;margin-bottom:4px;}
.np .np-tile .st-ititle{font-size:18px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
.np .np-tile .st-isum{font-size:15px;line-height:20px;margin-top:4px;color:#bfd0df;}
.np .np-running:before{content:"";display:inline-block;width:8px;height:8px;margin-right:8px;
    background:#60e4bc;border-radius:4px;vertical-align:2px;}
.np .np-toggle{display:inline-block;color:#9fd0ff;margin-right:10px;vertical-align:middle;}
.np .st-side{width:35%;bottom:4px;}
.np.st-wide .st-main{left:37%;}
.np .np-visual{display:table;width:100%;height:100%;table-layout:fixed;box-sizing:border-box;text-align:center;}
.np .np-visual>div{display:table-cell;vertical-align:middle;padding:10px;}
.np .np-visual .np-icon{width:68px;height:68px;}
.np .np-map{width:90%;height:92px;}
.np .np-info{margin-top:8px;font-size:17px;}
.np .np-info .np-head{margin-bottom:0;font-size:14px;line-height:18px;}
.np .st-txt{padding:9px 10px 9px 6px;}
.np .np-primary .st-lbl{font-weight:bold;}
.np .np-primary .st-row{height:88px;}
.np .np-primary .st-item{min-height:76px;}
.np .st-tip,.np .st-sub,.np .st-isum{color:#b3c5d6;}
.np .st-nav{margin-top:6px;}
.np .st-sw{height:44px;width:72px;border-radius:22px;}
.np .st-sw:after{width:34px;height:34px;top:5px;left:5px;border-radius:17px;}
.np .st-sw.on:after{left:33px;}
.np .st-seg button{height:44px;}
.np .st-pick{max-width:215px;white-space:normal;height:auto;min-height:44px;word-break:break-all;}
.np .st-opt{height:auto;min-height:52px;padding:8px;vertical-align:top;word-break:break-all;}
.np .np-status-row{table-layout:fixed;}
.np .np-status-row .st-ctl{width:46%;white-space:normal;word-break:break-all;color:#9fd0ff;}
.np .np-btns button{margin:0 10px 6px 0;}
.np .np-pick-title{margin:12px 0;}

.np .np-screen{position:relative;width:100%;height:0;padding-bottom:37.5%;box-sizing:border-box;
    background:#060b11;border:1px solid #8297a9;border-radius:5px;overflow:hidden;}
.np .np-zone-text{font-size:14px;line-height:18px;color:#bfd0df;margin-top:8px;}
.np .np-guides{position:absolute;left:0;top:0;width:100%;height:100%;}
.np .np-caption{font-size:20px;margin-top:18px;font-weight:bold;}
.np .np-zone .np-zone-text+.np-zone-text{margin-top:3px;}
.np .np-four .st-stack .st-txt{padding-top:4px;padding-bottom:4px;}
.np .np-detail .st-row,.np .np-detail .np-link,.np .np-preset{
    height:92px;margin:0;border:0;border-bottom:1px solid #2e4356;border-radius:0;}
.np .np-detail .np-link,.np .np-preset{width:100%;text-align:left;background:transparent;
    font-weight:bold;padding:0 36px 0 6px;}
.np .np-detail .st-lbl,.np .np-detail .st-ititle{font-weight:bold;font-size:17px;}
.np .np-detail .st-isum{font-size:15px;margin-top:4px;}
.np .np-detail .st-ctl{color:#9fd0ff;}
.np .np-detail .np-link:active,.np .np-preset:active{background:#24435f;}
.np .np-detail .np-preset span{float:right;color:#9fd0ff;font-size:20px;}
.np .np-four .st-row,.np .np-four .np-link,.np .np-preset{height:69px;min-height:44px;}
.np .np-amount{display:inline-block;width:88px;font-size:17px;text-align:center;vertical-align:middle;color:#eef3f7;}
.np .np-detail .np-log{margin-top:16px;}
@media screen and (min-width:900px){
  .nac-app .app-shell{max-height:604px;}
  .np .np-tile .np-icon{width:86px;height:86px;margin-bottom:10px;}
  .np .np-tile .st-ititle{font-size:26px;line-height:32px;}
  .np .np-tile .st-isum{font-size:21px;line-height:26px;margin-top:8px;}
  .np .st-acts button,.np .st-back{height:52px;font-size:20px;}
  .np .st-acts .st-refresh{width:56px;}
  .np .st-back{width:112px;height:56px;}
  .np .st-back:after{left:20px;}
  .np .np-visual>div{padding:20px;}
  .np .np-visual .np-icon{width:112px;height:112px;}
  .np .np-map{height:155px;}
  .np .np-info{margin-top:16px;font-size:22px;}
  .np .np-info .np-head,.np .np-zone-text{font-size:18px;line-height:24px;}
  .np .st-row{height:86px;font-size:20px;}
  .np .np-primary .st-row{height:148px;}
  .np .np-primary .st-item{min-height:122px;}
  .np .np-primary .st-lbl{font-size:22px;}
  .np .st-lbl{line-height:25px;}
  .np .st-tip{font-size:16px;line-height:21px;}
  .np .st-item{min-height:80px;margin-bottom:10px;}
  .np .st-step button,.np .st-step input,.np .st-seg button{height:52px;font-size:20px;}
  .np .st-step button{width:56px;}
  .np .st-step input{width:94px;}
  .np .np-caption{font-size:30px;margin-top:28px;}
  .np .np-detail .st-row,.np .np-detail .np-link{height:160px;}
  .np .np-four .st-row,.np .np-four .np-link,.np .np-preset{height:120px;}
  .np .np-detail .st-lbl,.np .np-detail .st-ititle,.np .np-preset{font-size:24px;line-height:30px;}
  .np .np-detail .st-isum{font-size:20px;line-height:26px;}
  .np .np-amount{font-size:22px;width:112px;}
}
.np .np-transfers{color:#bfd0df;font-size:15px;line-height:1.35;}
.np .np-transfers h2{color:#eef3f7;font-size:18px;margin:0 0 5px;}
.np .np-transfer,.np .np-recording,.np .np-downgrade{border-bottom:1px solid #304658;margin-bottom:12px;padding:6px 0 14px;}
.np .np-transfer{display:table;width:100%;table-layout:fixed;}
.np .np-transfer>div{display:table-cell;vertical-align:middle;}
.np .np-transfer .np-btns{width:190px;text-align:right;}
.np .np-transfer button{width:180px;padding:0 6px;margin:0;font-weight:bold;}
.np .np-transfers .np-copy{margin:0 0 14px;font-weight:bold;}
.np .np-recording h2 span{float:right;color:#9fd0ff;}
.np .np-retention,.np .np-compact{display:none;}
.np .np-access{padding:0 6px 10px;color:#bfd0df;font-size:14px;line-height:18px;border-bottom:1px solid #304658;}
.np .np-access .st-txt{padding-left:0;}
.np .np-access .st-ctl,.np .np-elm .st-ctl{padding-right:0;}
.np .np-access .st-lbl,.np .np-elm h2{color:#eef3f7;font-size:18px;font-weight:bold;}
.np .np-elm{padding:0 6px;}
.np .np-elm h2{margin:12px 0 4px;line-height:24px;}
.np .np-elm h2 span{float:right;color:#b3c5d6;font-size:14px;font-weight:normal;}
.np .np-elm .st-row{height:44px;}
.np .np-elm .st-txt{padding-left:0;}
.np .np-elm .st-ctl{word-break:normal;}
.np .np-visual .np-caption+.np-head{margin:8px 0 0;}
.np .np-platform-summary .np-caption{font-size:18px;margin:12px 0 8px;}
.np .np-platform-summary .np-head{font-size:14px;line-height:19px;margin:4px 0;}
.np .np-advanced .st-lbl{font-weight:bold;}
.np .np-guidance h2{color:#9fd0ff;font-size:17px;line-height:22px;margin:12px 0 0;padding:4px 6px 8px;}
.np .np-guidance section:first-child h2{margin-top:0;}
.np .np-guidance .st-row[data-path="LANE_TEST"] .st-tip{color:#ffd18a;}
.np .np-guidance .st-row[data-path="LANE_TEST"] .st-bad{color:#ff8a80;}
.np .np-platform .st-item{background:transparent;border:0;border-top:1px solid #304658;
    border-radius:0;padding-left:6px;margin:0;}
.np .np-platform .st-item:active{background:#24435f;}
.np .np-platform .st-nav{margin:0;}
.np .np-controls .st-changed .st-txt{padding-left:12px;}
.np .np-install-warning{display:block;color:#eef3f7;margin-top:6px;font-weight:normal;}
.np .np-confirm button{min-width:0;width:48%;max-width:216px;margin:0;}
.np .np-confirm button+button{margin-left:4%;}
.np .np-facts{border-top:1px solid #304658;}
.np .np-fact{padding:10px 6px;border-bottom:1px solid #2e4356;}
.np .np-fact-label{font-size:15px;line-height:20px;color:#b3c5d6;margin-bottom:3px;}
.np .np-fact-value{font-size:17px;line-height:23px;color:#9fd0ff;}
.np .np-speed-summary .np-caption{margin-bottom:6px;}
.np .np-speed-summary .np-head{margin:0;}
.np .np-qr{display:block;width:170px;height:170px;margin:0 auto;}
.np .np-about .np-zone-text{padding:12px 6px;}
.np .np-about a{color:#9fd0ff;}
.np .np-about .np-facts{border-top:0;}
.np .np-about-qr{display:none;}
@media screen and (min-width:900px){
  .np .np-access{font-size:19px;line-height:26px;padding-bottom:22px;}
  .np .np-access .st-lbl,.np .np-elm h2{font-size:24px;}
  .np .np-elm h2{margin:24px 0 14px;line-height:30px;}
  .np .np-elm h2 span,.np .np-visual .np-caption+.np-head{font-size:19px;line-height:26px;}
  .np .np-elm .st-row{height:84px;}
  .np .np-platform-summary .np-caption{font-size:25px;margin:20px 0 12px;}
  .np .np-guidance h2{font-size:21px;line-height:26px;margin-top:18px;}
  .np .np-platform-summary .np-head{font-size:18px;line-height:24px;}
  .np .np-platform .st-ititle{font-size:22px;}
  .np .np-transfers{font-size:19px;line-height:1.4;}
  .np .np-transfers h2{font-size:23px;margin-bottom:8px;}
  .np .np-transfer,.np .np-recording,.np .np-downgrade{padding:12px 0 22px;margin-bottom:20px;}
  .np .np-transfer .np-btns{width:230px;}
  .np .np-transfer button{width:216px;height:60px;font-size:19px;}
  .np .np-fact{padding:18px 6px;}
  .np .np-qr{width:290px;height:290px;}
  .np .np-fact-label{font-size:18px;line-height:24px;}
  .np .np-fact-value{font-size:22px;line-height:30px;}
}
/* The HTTP launcher has no factory controls covering the bottom of the display. */
.nac-app .app-shell.np-remote{max-height:none;}
.np-remote .np-responsive .sc-rail{display:none;}
.np-remote .np-responsive .sc-paged>.sc-body{right:0;scrollbar-width:thin;}
.np-remote .np-responsive .sc-body::-webkit-scrollbar{display:block;width:6px;}
.np-remote .np-responsive .sc-body::-webkit-scrollbar-thumb{background:#3b5368;border-radius:4px;}
.np-remote .np-responsive .np-detail .st-row{height:92px;}
.np-remote .np-responsive .np-usb .st-ctl{width:53%;white-space:normal;word-break:break-word;}
.np-remote .np-responsive .np-usb .st-row{table-layout:fixed;}
.np-remote .np-responsive .np-detail .np-link{height:auto;min-height:92px;padding-top:10px;padding-bottom:10px;}
@media screen and (max-width:899px){
  .np-remote .np-responsive .np-detail .st-row{height:60px;}
  .np-remote .np-responsive .np-detail .np-link{min-height:72px;}
}
@media screen and (max-width:760px){
  .np-remote .np-responsive .st-side{display:none;}
  .np-remote .np-responsive .st-main{left:0;}
  .np-remote .np-retention{display:block;margin:6px 0 12px;}
  .np-remote .np-compact{display:block;padding:6px 0 14px;border-bottom:1px solid #304658;
    color:#bfd0df;font-size:15px;line-height:22px;}
  .np-remote .np-compact strong{font-size:18px;color:#eef3f7;}
  .np-remote .np-compact .np-caption{font-size:18px;color:#eef3f7;margin:0;}
  .np-remote .np-compact .np-head{margin:2px 0 0;}
  .np-remote .np-access,.np-remote .np-elm{padding-left:0;padding-right:0;}
  .np-remote .np-access{font-size:15px;line-height:21px;padding-bottom:16px;}
  .np-remote .np-elm h2{margin-top:20px;}
  .np-remote .np-elm .st-row{height:58px;}
  .np-remote .np-compact .np-icon{float:left;width:44px;height:44px;margin-right:12px;}
  .np-remote .np-compact .np-map{display:block;width:100%;height:100px;margin:0 auto 10px;}
  .np-remote .np-platform-summary .np-caption{margin-bottom:6px;}
  .np-remote .np-advanced .np-compact .np-map{display:none;}
  .np-remote .np-swipe .np-zone{text-align:center;}
  .np-remote .np-speed-summary .np-caption{margin:0;}
  .np-remote .np-speed-summary .np-zone-text{margin-top:2px;}
  .np-remote .np-fact-label{font-size:14px;line-height:19px;}
  .np-remote .np-about-qr{display:block;padding:20px 0 10px;}
  .np-remote .np-about-qr .np-qr{width:150px;height:150px;}
  .np-remote .np-fact-value{font-size:16px;line-height:22px;}
  .np-remote .np-swipe .np-screen{width:240px;height:90px;padding:0;margin:0 auto 10px;}
  .np-remote .np-swipe .np-zone-text{margin-top:3px;}
  .np-remote .np-swipe .np-preset{height:64px;padding-right:10px;}
  .np-remote .np-controls .st-txt{padding:14px 8px 14px 6px;}
  .np-remote .np-controls .st-ctl{padding-right:0;}
  .np-remote .np-controls .st-tip{font-size:14px;line-height:19px;margin-top:5px;}
  .np-remote .np-platform .st-lbl{font-size:17px;}
  .np-remote .np-controls .st-step input{font-size:18px;}
}
@media screen and (max-width:560px){
  .np-remote .np-swipe .np-amount{width:52%;}
  .np-remote .np-responsive .np-controls .st-stack{height:auto;}
  .np-remote .np-controls .st-stack .st-ctl{padding:0 6px 14px;}
  .np-remote .np-controls .st-step{display:block;}
  .np-remote .np-controls .st-step button{width:24%;}
  .np-remote .np-controls .st-step input{width:46%;margin:0 3%;}
}
@media screen and (max-width:599px){
  .np-remote .np-elm .st-row,.np-remote .np-elm .st-txt,.np-remote .np-elm .st-ctl{
      display:block;width:auto;height:auto;text-align:left;}
  .np-remote .np-elm .st-txt{padding:12px 0 3px;}
  .np-remote .np-elm .st-ctl{padding:0 0 12px;}
  .np-remote .np-access .st-row{height:76px;}
  .np-remote .np-elm h2 span{font-size:13px;}
  .np-remote .np-transfer,.np-remote .np-transfer>div,.np-remote .np-transfer .np-btns{display:block;width:100%;}
  .np-remote .np-transfer button{width:100%;}
  .np-remote .np .st-back{width:44px;padding:0;margin-right:6px;}
  .np-remote .st-back:before{content:none;}
  .np-remote .st-acts span button{width:44px;padding:0;margin-left:5px;font-size:0;}
  .np-remote .np .st-acts .np-icon{margin:0;}
  .np-remote .st .st-title{font-size:17px;}
  .np-remote .np-tiles{position:static;}
  .np-remote .np-tile{position:static;width:49%;height:164px;margin-bottom:8px;padding:4px;}
  .np-remote .np-tile:nth-child(odd){margin-right:2%;}
  .np-remote .np-tile .st-ititle{font-size:15px;white-space:normal;}
  .np-remote .np-tile .st-isum{font-size:13px;line-height:17px;}
}
`;

const page =
    '.np .np-head{font-size:15px;line-height:20px;color:#9fb2c3;margin:2px 0 10px;}' +
    '.np .np-empty{font-size:17px;color:#9fb2c3;padding:16px 4px;}' +
    '.np .np-note{border:1px solid #4aa3f0;border-radius:10px;background:#1e2c39;padding:14px 16px;margin:4px 0 12px;' +
    'font-size:17px;line-height:24px;color:#cfe0ee;}' +
    '.np .np-note-title{font-size:20px;font-weight:bold;color:white;margin:0 0 6px;}' +
    '.np .np-btns{margin-top:12px;}' +
    '.np .np-btns button{min-width:160px;height:52px;padding:0 20px;border:1px solid #3b5368;border-radius:8px;' +
    'background:#24435f;}' +
    '.np .np-btns .st-primary{background:#2f7fc4;border-color:#4aa3f0;}' +
    '.np .np-pick-title{font-size:18px;margin:0 0 10px;}' +
    '.np .np-log{font-size:15px;}' +
    '.np .np-copy{margin-top:12px;}' +
    '.np .np-qr{display:block;margin:12px 0 8px;}' +
    '.np .np-qr-url{font-size:18px;color:white;}' +
    '.np .np-drive{display:block;width:100%;height:auto;min-height:60px;margin:10px 0 0;padding:8px 14px;' +
    'text-align:left;background:#24435f;}' +
    '.np .np-area{position:absolute;min-width:2px;min-height:2px;background:#2f7fc4;border:1px solid #4aa3f0;' +
    'box-sizing:border-box;}' +
    '.np .np-area.np-off{background:#3b5368;border-color:#9fb2c3;}';

export default base + setup + page + toolbox;
