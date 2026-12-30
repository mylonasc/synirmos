// Category meaning is independent of the palette. Both renderers use these labels.
export const categories = {
  capture: 'Capture & parsing',
  proposal: 'Schema & proposals',
  persistence: 'Graph & writes',
  retrieval: 'Search & retrieval',
};

export const arrowLabels = {
  direct: 'Direct graph flow',
  optional: 'Optional path or read-only feedback',
};

export const arrowKind = edge => edge.optional ? 'optional' : 'direct';

const tone = (fill, border, accent, ink = accent) => ({ fill, border, accent, ink });

export const defaultTheme = 'tokyo-night';
export const themes = {
  'tokyo-night': {
    label: 'Tokyo Night',
    scheme: 'dark',
    colors: {
      page: '#16161e', surface: '#24283b', canvas: '#1a1b26', grid: '#373c55',
      header: '#1e2132', glow: '#2b3551', border: '#515877',
      text: '#e3e9ff', muted: '#bcc6e8', accent: '#7aa2f7', accentInk: '#191c2b',
      hover: '#303853', pressed: '#38476b', focus: '#e0af68', shadow: '#090a1466',
      group: '#202437', groupBorder: '#7181a9', groupText: '#c2d0f5',
    },
    tones: {
      capture: tone('#252f46', '#566fa3', '#9ab8fc'),
      proposal: tone('#312841', '#80639d', '#d4b4fc'),
      persistence: tone('#362d32', '#93714d', '#f2c689'),
      retrieval: tone('#203638', '#4e827e', '#86e0d4'),
    },
    arrows: {
      direct: { line: '#aabbe1', pulse: '#f3f6ff' },
      optional: { line: '#c9a7ef', pulse: '#fff0ff' },
    },
  },
  daylight: {
    label: 'Daylight',
    scheme: 'light',
    colors: {
      page: '#eaf0f6', surface: '#ffffff', canvas: '#f7fafc', grid: '#cadae8',
      header: '#eef5fc', glow: '#d9eafa', border: '#b8c9dc',
      text: '#142b40', muted: '#334e65', accent: '#254f82', accentInk: '#ffffff',
      hover: '#e8f1fa', pressed: '#d7e8fa', focus: '#94611b', shadow: '#132b4930',
      group: '#edf3fa', groupBorder: '#7791ad', groupText: '#304c6e',
    },
    tones: {
      capture: tone('#eef5ff', '#b5cae6', '#3966a3', '#214e87'),
      proposal: tone('#f7f0fc', '#d8c5e9', '#8252a5', '#663785'),
      persistence: tone('#fdf3e4', '#e5c797', '#9c6719', '#73470c'),
      retrieval: tone('#e9f7f4', '#b1d8d0', '#237d70', '#175b51'),
    },
    arrows: {
      direct: { line: '#385773', pulse: '#69bde5' },
      optional: { line: '#865aa1', pulse: '#bc89cf' },
    },
  },
};
