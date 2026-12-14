// The small React surface the page uses, from Preact core (as in the bridge app). Webpack
// aliases `react` and `react-dom` here instead of preact/compat.
export {useState, useEffect, useLayoutEffect, useRef} from 'preact/hooks';
export {render} from 'preact';
