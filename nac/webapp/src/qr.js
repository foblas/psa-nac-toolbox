// A QR code for short text such as http://<NAC>:18303/: byte mode, error correction level M,
// versions 1-6 (up to 106 bytes), the mask with the lowest penalty. Follows ISO/IEC 18004 as
// Project Nayuki's QR Code generator (MIT) lays it out; small enough to ship in the NAC page.
// qrCode(text): {size, version, mask, dark(x, y)} or null when the text is too long; qrCode(text, mask)
// uses that mask (0-7), for tests.

// Per version (index 1-6), level M: [data codewords per block, blocks, ECC codewords per block]
const BLOCKS = [null, [16, 1, 10], [28, 1, 16], [44, 1, 26], [32, 2, 18], [43, 2, 24], [27, 4, 16]];
const ALIGN = [null, [], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34]];

function mul(x, y) {                // in GF(2^8) with the polynomial 0x11D
    let z = 0;
    for (let i = 7; i >= 0; i--) {
        z = (z << 1) ^ ((z >>> 7) * 0x11D);
        z ^= ((y >>> i) & 1) * x;
    }
    return z;
}

function divisor(degree) {
    const result = [];
    for (let i = 0; i < degree - 1; i++) { result.push(0); }
    result.push(1);
    let root = 1;
    for (let i = 0; i < degree; i++) {
        for (let j = 0; j < result.length; j++) {
            result[j] = mul(result[j], root);
            if (j + 1 < result.length) { result[j] ^= result[j + 1]; }
        }
        root = mul(root, 0x02);
    }
    return result;
}

function remainder(data, div) {
    const result = div.map(() => 0);
    data.forEach(b => {
        const factor = b ^ result.shift();
        result.push(0);
        div.forEach((coef, i) => { result[i] ^= mul(coef, factor); });
    });
    return result;
}

// The data codewords: mode, count, bytes, terminator and padding
function codewords(bytes, capacity) {
    const bits = [];
    const put = (value, length) => { for (let i = length - 1; i >= 0; i--) { bits.push((value >>> i) & 1); } };
    put(4, 4);
    put(bytes.length, 8);
    bytes.forEach(b => put(b, 8));
    put(0, Math.min(4, capacity * 8 - bits.length));
    while (bits.length % 8) { bits.push(0); }
    const out = [];
    for (let i = 0; i < bits.length; i += 8) {
        let b = 0;
        for (let j = 0; j < 8; j++) { b = (b << 1) | bits[i + j]; }
        out.push(b);
    }
    for (let pad = 0xEC; out.length < capacity; pad ^= 0xEC ^ 0x11) { out.push(pad); }
    return out;
}

function masked(mask, x, y) {
    switch (mask) {
    case 0: return (x + y) % 2 === 0;
    case 1: return y % 2 === 0;
    case 2: return x % 3 === 0;
    case 3: return (x + y) % 3 === 0;
    case 4: return (Math.floor(x / 3) + Math.floor(y / 2)) % 2 === 0;
    case 5: return x * y % 2 + x * y % 3 === 0;
    case 6: return (x * y % 2 + x * y % 3) % 2 === 0;
    default: return ((x + y) % 2 + x * y % 3) % 2 === 0;
    }
}

// Lower is easier to read: long runs, 2x2 blocks, finder-like patterns, imbalance
function penalty(m, size) {
    let score = 0;
    let dark = 0;
    const at = (x, y, across) => (across ? m[y][x] : m[x][y]);
    for (let across = 0; across < 2; across++) {
        for (let a = 0; a < size; a++) {
            let run = 1;
            for (let b = 1; b <= size; b++) {
                if (b < size && at(b, a, across) === at(b - 1, a, across)) { run++; continue; }
                if (run >= 5) { score += run - 2; }
                run = 1;
            }
            for (let b = 0; b + 7 <= size; b++) {
                let finder = true;
                for (let k = 0; k < 7; k++) { finder = finder && at(b + k, a, across) === (k !== 1 && k !== 5); }
                if (!finder) { continue; }
                let before = b >= 4;
                let after = b + 11 <= size;
                for (let k = 1; k <= 4; k++) {
                    before = before && !at(b - k, a, across);
                    after = after && !at(b + 6 + k, a, across);
                }
                if (before || after) { score += 40; }
            }
        }
    }
    for (let y = 0; y < size; y++) {
        for (let x = 0; x < size; x++) {
            if (m[y][x]) { dark++; }
            if (x + 1 < size && y + 1 < size && m[y][x] === m[y][x + 1] && m[y][x] === m[y + 1][x] &&
                m[y][x] === m[y + 1][x + 1]) { score += 3; }
        }
    }
    const total = size * size;
    return score + (Math.ceil(Math.abs(dark * 20 - total * 10) / total) - 1) * 10;
}

export function qrBytes(text) {
    const utf8 = unescape(encodeURIComponent(text));
    const out = [];
    for (let i = 0; i < utf8.length; i++) { out.push(utf8.charCodeAt(i)); }
    return out;
}

export function qrCode(text, forced) {
    const bytes = qrBytes(text);
    let version = 1;
    while (version < BLOCKS.length && BLOCKS[version][0] * BLOCKS[version][1] * 8 < 12 + 8 * bytes.length) { version++; }
    if (version >= BLOCKS.length) { return null; }
    const [perBlock, blocks, eccLength] = BLOCKS[version];
    const size = 17 + 4 * version;

    // the codewords: data and ECC, each interleaved across the blocks
    const data = codewords(bytes, perBlock * blocks);
    const div = divisor(eccLength);
    const parts = [];
    for (let i = 0; i < blocks; i++) {
        const block = data.slice(i * perBlock, (i + 1) * perBlock);
        parts.push({data: block, ecc: remainder(block, div)});
    }
    const all = [];
    for (let i = 0; i < perBlock; i++) { parts.forEach(p => all.push(p.data[i])); }
    for (let i = 0; i < eccLength; i++) { parts.forEach(p => all.push(p.ecc[i])); }

    const modules = [];
    const fixed = [];
    for (let y = 0; y < size; y++) {
        modules.push([]);
        fixed.push([]);
        for (let x = 0; x < size; x++) { modules[y].push(false); fixed[y].push(false); }
    }
    const set = (x, y, dark) => { modules[y][x] = dark; fixed[y][x] = true; };
    for (let i = 0; i < size; i++) { set(6, i, i % 2 === 0); set(i, 6, i % 2 === 0); }
    [[3, 3], [size - 4, 3], [3, size - 4]].forEach(([cx, cy]) => {
        for (let dy = -4; dy <= 4; dy++) {
            for (let dx = -4; dx <= 4; dx++) {
                const x = cx + dx;
                const y = cy + dy;
                const d = Math.max(Math.abs(dx), Math.abs(dy));
                if (x >= 0 && x < size && y >= 0 && y < size) { set(x, y, d !== 2 && d !== 4); }
            }
        }
    });
    const align = ALIGN[version];
    align.forEach((cx, i) => align.forEach((cy, j) => {
        if ((i === 0 && j === 0) || (i === 0 && j === align.length - 1) || (i === align.length - 1 && j === 0)) { return; }
        for (let dy = -2; dy <= 2; dy++) {
            for (let dx = -2; dx <= 2; dx++) { set(cx + dx, cy + dy, Math.max(Math.abs(dx), Math.abs(dy)) !== 1); }
        }
    }));
    function format(mask) {         // level M (00) and the mask, BCH-coded, in both copies
        const value = mask;
        let rem = value;
        for (let i = 0; i < 10; i++) { rem = (rem << 1) ^ ((rem >>> 9) * 0x537); }
        const bits = ((value << 10) | rem) ^ 0x5412;
        const bit = i => ((bits >>> i) & 1) === 1;
        for (let i = 0; i <= 5; i++) { set(8, i, bit(i)); }
        set(8, 7, bit(6));
        set(8, 8, bit(7));
        set(7, 8, bit(8));
        for (let i = 9; i < 15; i++) { set(14 - i, 8, bit(i)); }
        for (let i = 0; i < 8; i++) { set(size - 1 - i, 8, bit(i)); }
        for (let i = 8; i < 15; i++) { set(8, size - 15 + i, bit(i)); }
        set(8, size - 8, true);
    }
    format(0);                      // reserves its modules before the data goes in

    let i = 0;
    for (let right = size - 1; right >= 1; right -= 2) {
        if (right === 6) { right = 5; }
        for (let vert = 0; vert < size; vert++) {
            for (let j = 0; j < 2; j++) {
                const x = right - j;
                const y = ((right + 1) & 2) === 0 ? size - 1 - vert : vert;
                if (!fixed[y][x] && i < all.length * 8) {
                    modules[y][x] = ((all[i >>> 3] >>> (7 - (i & 7))) & 1) === 1;
                    i++;
                }
            }
        }
    }

    function apply(mask) {
        for (let y = 0; y < size; y++) {
            for (let x = 0; x < size; x++) {
                if (!fixed[y][x] && masked(mask, x, y)) { modules[y][x] = !modules[y][x]; }
            }
        }
    }
    let best = forced === undefined ? 0 : forced;
    let lowest = Infinity;
    for (let mask = 0; mask < 8 && forced === undefined; mask++) {
        apply(mask);
        format(mask);
        const score = penalty(modules, size);
        if (score < lowest) { lowest = score; best = mask; }
        apply(mask);                // undo (an XOR)
    }
    apply(best);
    format(best);
    return {size, version, mask: best, dark: (x, y) => modules[y][x]};
}
