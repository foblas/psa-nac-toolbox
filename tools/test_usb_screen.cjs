'use strict';

// Run with Playwright and Chrome as for nac/webapp/test/layout.cjs. No NAC, server or network.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const {chromium} = require('playwright');
const acorn = require('../nac/webapp/node_modules/acorn');
const script = fs.readFileSync(path.join(__dirname, '../nac/apps/usbupdate/start.d/40-usbupdate.sh'), 'utf8');
const html = script.split("ui_page() {\n    cat << 'EOF'\n")[1].split('\nEOF\n')[0];
acorn.parse(html.split('<script>')[1].split('</script>')[0], {ecmaVersion: 5});
const prior = ['NAC release 18', 'aafs: installed 18', 'aanav: installed 18', 'aawifi: installed 18'];
const installing = {busy:true, bad:0, release:'18', step:4, total:6, title:'Installing NAC release 18',
    text:'App service (4 of 6)', lines:prior.concat(''), saved:0, error:''};
const success = {...installing, busy:false, step:6, title:'NAC release 18 is installed',
    text:'You can remove the drive.', lines:prior.concat('appserver: installed 18','topswipe: installed 18','usbupdate: installed 18','')};
const failed = {...success, bad:1, title:"The update isn't complete", saved:1,
    error:'topswipe: install.sh failed, plug the stick in again to retry'};
failed.lines = prior.concat(failed.error, 'usbupdate: installed 18', '');

async function checkThemes(page) {
    const {BRANDS, AMBIENCES} = await import('../nac/webapp/src/shared/theme.js');
    for (const [brand, key] of Object.entries(BRANDS)) {
        for (const [id, entry] of Object.entries(AMBIENCES[key])) {
            const matches = await page.evaluate(([brand, id, bright]) => {
                Device.GetCarBrand = () => brand;
                Device.GetHMITheme = () => id;
                window.dispatchEvent(new Event('themeSet'));
                const rgb = bright.match(/../g).map(hex => parseInt(hex, 16));
                const expected = 'rgb(' + rgb.join(', ') + ')';
                return getComputedStyle(document.querySelector('#fill')).backgroundColor === expected &&
                    getComputedStyle(document.querySelector('#arrow')).stroke === expected;
            }, [Number(brand), Number(id), entry[2].slice(1)]);
            assert.ok(matches, key + ' ' + entry[0]);
        }
    }
}

async function check(browser, dir, width, height) {
    const page = await browser.newPage({viewport:{width,height}, offline:true});
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('request', r => { if (!r.url().startsWith('file:')) { errors.push(r.url()); } });
    page.on('websocket', ws => errors.push(ws.url()));
    page.setDefaultTimeout(4000);
    const status = s => fs.writeFileSync(path.join(dir, 'status.js'), 'nacUpdate(' + JSON.stringify(s) + ');');
    const set = s => page.evaluate(data => window.nacUpdate(data), s);
    const visible = id => page.locator('#' + id).isVisible();
    async function layout(name) {
        const issues = await page.evaluate(() => {
            const issues = [], limit = innerWidth === 800 ? 363 : Math.min(innerHeight, 620);
            const footer = document.getElementById('notice').getBoundingClientRect();
            for (const e of document.querySelectorAll('button,#notice,#info,#panel,#header,#lines,#title,#description,.entry')) {
                const b = e.getBoundingClientRect();
                if (!b.width) { continue; }
                if (b.left < 0 || b.right > innerWidth || b.bottom > limit || b.top < 0 ||
                    (e.id !== 'notice' && b.bottom > footer.top) ||
                    (e.tagName === 'BUTTON' && b.height < 44) ||
                    (e.id !== 'lines' && e.scrollHeight > e.clientHeight + 1) ||
                    e.scrollWidth > e.clientWidth + 1) { issues.push(e.id || e.className); }
            }
            return issues;
        });
        assert.deepEqual(issues, [], width + 'x' + height + ' ' + name + ': ' + issues);
        if (process.env.NAC_SHOTS) {
            await page.screenshot({path:path.join(process.env.NAC_SHOTS, 'usb-' + height + '-' + name + '.png')});
        }
    }

    status(installing);
    await page.goto(pathToFileURL(path.join(dir, 'update.html')).href);
    const colour = () => page.locator('#fill').evaluate(e => getComputedStyle(e).backgroundColor);
    assert.equal(await colour(), 'rgb(74, 163, 240)');
    assert.equal(await page.locator('#title').innerText(), 'App service');
    assert.ok(!await visible('back') && await visible('keep'));
    await page.addInitScript(() => {
        window.Device = {GetCarBrand: () => 0, GetHMITheme: () => 2};
        window.HMI = {Settings:window};
    });
    await page.reload();
    assert.equal(await colour(), 'rgb(255, 83, 99)');
    await layout('install');
    await checkThemes(page);
    await page.evaluate(() => {
        Device.GetCarBrand = () => 0;
        Device.GetHMITheme = () => 3;
        window.dispatchEvent(new Event('themeSet'));
    });
    assert.equal(await colour(), 'rgb(181, 236, 26)');
    await page.click('#details');
    await layout('details');
    await page.click('#back');
    assert.ok(!await visible('back'));
    await page.click('#details');
    status(success);
    await page.waitForSelector('#safe');
    assert.ok(await visible('back') && !await visible('log') && !await visible('keep'));
    await layout('success');
    const panelColour = () => page.locator('#panel').evaluate(e => getComputedStyle(e).color);
    assert.equal(await panelColour(), 'rgb(92, 222, 178)');
    for (const [name, s] of Object.entries({
        start: {...installing, text:'Starting the apps', step:5},
        remove: {...installing, title:'Removing', text:'Android Auto full screen', release:'', total:0},
        partial: failed,
        invalid: {...failed, title:'Nothing was updated', release:'', saved:0, error:'bad: invalid NAC release archive'},
        single: {...installing, release:'', total:1, step:1, text:'Android Auto full screen (1 of 1)', lines:['']},
        earlierFailure: {...installing, bad:1, error:failed.error}
    })) {
        await set(s);
        await layout(name);
        if (s.bad && !s.busy) { assert.equal(await panelColour(), 'rgb(255, 191, 99)'); }
    }
    await set({...failed, error:'x'.repeat(240), lines:Array(22).fill('<b>literal</b>' + 'x'.repeat(120)).concat('')});
    await page.click('#details');
    await layout('long');
    assert.equal(await page.locator('#lines b').count(), 0);
    for (let i = 0; i < 50 && await page.isEnabled('#down'); i++) { await page.click('#down'); }
    assert.ok(!await page.isEnabled('#down') && await page.isEnabled('#up'));
    await page.click('#up');
    await page.click('#back');
    assert.deepEqual(errors, []);
    await page.close();
    console.log(width + ' x ' + height + ' passed');
}

(async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'usb-screen-'));
    const browser = await chromium.launch({channel:'chrome', headless:true, args:['--disable-gpu']});
    try {
        fs.writeFileSync(path.join(dir, 'update.html'), html);
        for (const [w,h] of [[800,363],[1280,582],[1280,620],[1280,720]]) { await check(browser, dir, w, h); }
    } finally {
        await browser.close();
        fs.rmSync(dir, {recursive:true, force:true});
    }
})().catch(err => { console.error(err); process.exitCode = 1; });
