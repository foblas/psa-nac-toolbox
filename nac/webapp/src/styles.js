// The page's styles: the bridge app's base rules (its src/styles.js, the parts the page
// uses), the shared Setup frame (shared/styles.js, unchanged) and the page's own `np-` rules.
// Block and absolute layout only: QtWebKit 5.5 on the NAC.
import setup from './shared/styles';

const base = '.nac-app{position:absolute;top:0;right:0;bottom:0;left:0;' +
    'background:#17212b;color:white;font:18px sans-serif;padding:8px;box-sizing:border-box;' +
    'word-wrap:break-word;}' +
    '.nac-app .app-shell{position:relative;width:100%;height:100%;max-width:1200px;margin:0 auto;}' +
    '.nac-app button{display:inline-block;vertical-align:middle;font:18px sans-serif;color:white;max-width:100%;' +
    'box-sizing:border-box;}' +
    '.nac-app pre{white-space:pre-wrap;word-wrap:break-word;font:13px monospace;line-height:1.35;color:#cfe0ee;' +
    'background:#1e2c39;border:1px solid #2c3e4f;border-radius:8px;padding:8px 12px;margin:0 0 10px;}';

// The NAC browser's back arrow and menu sit over the bottom-left corner of the page (about
// x 15-160, y 620-700 of 1280 x 720; docs/research/NAC_BROWSER.md): the sidebar stops above it.
const page = '.np .st-side{bottom:110px;}' +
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
    // The drive popup covers the whole page, over the scroller and the sidebar
    '.np .np-veil{position:fixed;top:0;right:0;bottom:0;left:0;z-index:10;background:rgba(8,13,18,.8);}' +
    '.np .np-popup{width:560px;max-width:92%;max-height:92%;margin:40px auto 0;padding:18px 20px;overflow-y:auto;' +
    'box-sizing:border-box;border:1px solid #4aa3f0;border-radius:10px;background:#1e2c39;}' +
    '.np .np-drive{display:block;width:100%;height:auto;min-height:60px;margin:10px 0 0;padding:8px 14px;' +
    'text-align:left;background:#24435f;}' +
    // Swipe volume's area on a drawing of the screen: 1920 x 720 at an eighth
    '.np .np-zone{position:relative;min-height:92px;margin:0 0 12px;}' +
    '.np .np-screen{position:absolute;left:0;top:0;width:242px;height:92px;border:1px solid #3b5368;' +
    'border-radius:4px;background:#0f171f;box-sizing:border-box;overflow:hidden;}' +
    '.np .np-area{position:absolute;min-width:2px;min-height:2px;background:#2f7fc4;border:1px solid #4aa3f0;' +
    'box-sizing:border-box;}' +
    '.np .np-area.np-off{background:#3b5368;border-color:#9fb2c3;}' +
    '.np .np-zone-text{margin-left:256px;font-size:15px;line-height:20px;color:#9fb2c3;}';

export default base + setup + page;
