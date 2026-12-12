import { describe, it, expect } from 'vitest';
import { buildHighlightedHtml, escapeHtml } from '../editorHighlight';
import type { IssueSeverity } from '../issueSummary';

const sev = (entries: Array<[number, IssueSeverity]>) => new Map(entries);

describe('escapeHtml', () => {
  it('escapes the three HTML-significant characters', () => {
    expect(escapeHtml('<a & b>')).toBe('&lt;a &amp; b&gt;');
  });

  it('leaves quotes alone (attribute escaping is the caller’s job)', () => {
    expect(escapeHtml('say "hi"')).toBe('say "hi"');
  });
});

describe('buildHighlightedHtml — plain output', () => {
  const text = [
    '# a comment',
    '[stepper_x]',
    'microsteps: 16',
    '  # indented comment',
    '[include macros.cfg]',
    '',
    'plain text',
  ].join('\n');

  it('renders a mixed file with the value token (key/sep/value, G3)', () => {
    expect(buildHighlightedHtml(text)).toBe(
      '<span style="color: var(--color-text-secondary)"># a comment</span>\n' +
        '<span style="color: var(--color-syntax-section)">[stepper_x]</span>\n' +
        '<span style="color: var(--color-syntax-key)">microsteps</span><span style="color: var(--color-text-secondary)">: </span><span style="color: var(--color-syntax-value)">16</span>\n' +
        '<span style="color: var(--color-text-secondary)">  # indented comment</span>\n' +
        '<span style="color: var(--color-syntax-include)">[include macros.cfg]</span>\n' +
        ' \n' +
        'plain text',
    );
  });

  it('renders a commented-out section header as a comment line (comment branch wins)', () => {
    // Pre-existing precedence, preserved byte-for-byte: the comment test runs
    // first, so the section regex's optional `#` prefix never fires and the
    // whole line stays grey.
    expect(buildHighlightedHtml('#[probe]')).toBe(
      '<span style="color: var(--color-text-secondary)">#[probe]</span>',
    );
  });

  it('renders an [include ...] line with the include token (branch order fixed, round-1 A-03)', () => {
    // The INCLUDE branch now runs BEFORE the section branch: SECTION_RE also
    // matches `[include …]`, so the include color was unreachable and every
    // include header painted as a plain section header.
    expect(buildHighlightedHtml('[include macros.cfg]')).toBe(
      '<span style="color: var(--color-syntax-include)">[include macros.cfg]</span>',
    );
  });

  it('escapes HTML in every branch exactly once', () => {
    expect(buildHighlightedHtml('<b>')).toBe('&lt;b&gt;');
    expect(buildHighlightedHtml('[a<b]')).toBe('<span style="color: var(--color-syntax-section)">[a&lt;b]</span>');
    expect(buildHighlightedHtml('key: <value>')).toBe(
      '<span style="color: var(--color-syntax-key)">key</span><span style="color: var(--color-text-secondary)">: </span><span style="color: var(--color-syntax-value)">&lt;value&gt;</span>',
    );
  });

  it('joins lines with newlines — ONE text block, never per-line boxes', () => {
    expect(buildHighlightedHtml('a\nb')).toBe('a\nb');
    expect(buildHighlightedHtml('a\nb')).not.toContain('display:block');
  });

  it('renders a trailing newline as an extra empty line, like the textarea', () => {
    expect(buildHighlightedHtml('a\n')).toBe('a\n ');
  });

  it('does not wrap anything without severities', () => {
    expect(buildHighlightedHtml(text)).not.toContain('kl-line');
    expect(buildHighlightedHtml(text, { lineSeverities: new Map() })).toBe(buildHighlightedHtml(text));
  });
});

describe('buildHighlightedHtml — inline tints', () => {
  const text = 'alpha\nbroken\nwarned\nnoted\nlast';

  it('wraps the tinted line’s own markup, inline', () => {
    const html = buildHighlightedHtml(text, { lineSeverities: sev([[2, 'error']]) });
    expect(html).toContain('<span class="kl-line-error">broken</span>');
    // No box-creating display: the tint must ride the line's own line box.
    expect(html).not.toContain('display:');
    expect(html).not.toContain('position:');
  });

  it('tints warnings and leaves info alone', () => {
    const html = buildHighlightedHtml(text, { lineSeverities: sev([[3, 'warning'], [4, 'info']]) });
    expect(html).toContain('<span class="kl-line-warning">warned</span>');
    expect(html).toContain('\nnoted\n');
    expect(html).not.toContain('kl-line-info');
  });

  it('wraps only the tinted lines, leaving the rest byte-identical', () => {
    const html = buildHighlightedHtml(text, { lineSeverities: sev([[5, 'error']]) });
    expect(html.match(/class="kl-line/g)).toHaveLength(1);
    expect(html).toBe('alpha\nbroken\nwarned\nnoted\n<span class="kl-line-error">last</span>');
  });

  it('keeps the newline structure intact (line count is unchanged)', () => {
    const html = buildHighlightedHtml(text, { lineSeverities: sev([[1, 'error'], [5, 'error']]) });
    expect(html.split('\n')).toHaveLength(5);
  });

  it('keeps a line’s own syntax markup inside the tint wrapper', () => {
    expect(buildHighlightedHtml('[stepper_x]\n', { lineSeverities: sev([[1, 'error']]) })).toBe(
      '<span class="kl-line-error"><span style="color: var(--color-syntax-section)">[stepper_x]</span></span>\n ',
    );
  });

  it('tints a line whose text is empty', () => {
    expect(buildHighlightedHtml('a\n\nb', { lineSeverities: sev([[2, 'warning']]) })).toBe(
      'a\n<span class="kl-line-warning"> </span>\nb',
    );
  });

  it('ignores a tint for a line beyond the end of the text', () => {
    expect(buildHighlightedHtml('a', { lineSeverities: sev([[99, 'error']]) })).toBe('a');
  });

  it('escapes once with a tint present', () => {
    expect(buildHighlightedHtml('key: <v>', { lineSeverities: sev([[1, 'error']]) })).toBe(
      '<span class="kl-line-error"><span style="color: var(--color-syntax-key)">key</span><span style="color: var(--color-text-secondary)">: </span><span style="color: var(--color-syntax-value)">&lt;v&gt;</span></span>',
    );
  });
});

describe('buildHighlightedHtml — inline ghost text', () => {
  it('injects the ghost at the caret column, inline', () => {
    const html = buildHighlightedHtml('rotation_di', { ghost: { line: 1, column: 11, text: 'stance: ' } });
    // The text after the caret is empty, and an empty remainder renders as a
    // space — the same rule that keeps an empty line a full line box.
    expect(html).toBe('rotation_di<span class="kl-ghost">stance: </span> ');
    expect(html).not.toContain('display:');
    expect(html).not.toContain('position:');
  });

  it('places it on the right line only', () => {
    const html = buildHighlightedHtml('a\nb\nc', { ghost: { line: 2, column: 1, text: 'XY' } });
    expect(html).toBe('a\nb<span class="kl-ghost">XY</span> \nc');
  });

  it('escapes the ghost text', () => {
    expect(buildHighlightedHtml('x', { ghost: { line: 1, column: 1, text: '<b>' } })).toBe(
      'x<span class="kl-ghost">&lt;b&gt;</span> ',
    );
  });

  it('keeps the newline structure (the ghost adds no line)', () => {
    const html = buildHighlightedHtml('a\nb', { ghost: { line: 1, column: 1, text: 'Z' } });
    expect(html.split('\n')).toHaveLength(2);
  });

  it('is a no-op for an empty suggestion or a line out of range', () => {
    expect(buildHighlightedHtml('a', { ghost: { line: 1, column: 1, text: '' } })).toBe('a');
    expect(buildHighlightedHtml('a', { ghost: { line: 9, column: 0, text: 'Z' } })).toBe('a');
  });

  it('sits inside the tint wrapper when the line is flagged', () => {
    const html = buildHighlightedHtml('abc', {
      lineSeverities: sev([[1, 'error']]),
      ghost: { line: 1, column: 3, text: 'd' },
    });
    expect(html).toBe('<span class="kl-line-error">abc<span class="kl-ghost">d</span> </span>');
  });

  it('renders the line markup around the caret split', () => {
    const html = buildHighlightedHtml('key: va', { ghost: { line: 1, column: 7, text: 'lue' } });
    expect(html).toContain('<span class="kl-ghost">lue</span>');
    expect(html).toContain('key');
    expect(html).toContain('va');
  });

  it('leaves untinted, ghost-free output byte-identical', () => {
    expect(buildHighlightedHtml('a\nb', { ghost: null })).toBe(buildHighlightedHtml('a\nb'));
  });
});

describe('tint precedence (editable-pending round, 2026-10-05)', () => {
  it('pending paints its line green in the overlay', () => {
    const html = buildHighlightedHtml('a = 1\nb = 2', { pendingAdded: new Set([2]) });
    const [first, second] = html.split('\n');
    expect(first).not.toContain('kl-line-pending');
    // Full-row inline mark (2026-10-07 law): the pending tint stretches
    // across the row via kl-row-full, still as the line's own inline span.
    expect(second.startsWith('<span class="kl-line-pending kl-row-full">')).toBe(true);
  });

  it('error beats warning beats pending beats current-line', () => {
    // One tint class per line, strongest wins.
    const html = buildHighlightedHtml('x\ny\nz\nw', {
      lineSeverities: new Map([[1, 'error' as const], [2, 'warning' as const]]),
      pendingAdded: new Set([3]),
      currentLine: 1,
      currentLineFocused: true,
    });
    const rows = html.split('\n');
    expect(rows[0]).toContain('class="kl-line-error"');
    expect(rows[0]).not.toContain('kl-line-current');
    expect(rows[1]).toContain('class="kl-line-warning"');
    expect(rows[2]).toContain('class="kl-line-pending kl-row-full"');
    expect(rows[2]).not.toContain('kl-line-current'); // pending beats the caret
    expect(rows[3]).not.toContain('kl-line-current'); // only ONE line carries it
    // sanity: current line itself paints when nothing stronger claims it
    const plain = buildHighlightedHtml('x\ny', { currentLine: 2, currentLineFocused: true });
    expect(plain.split('\n')[1]).toContain('class="kl-line-current"');
  });

  it('an unfocused caret line paints the fainter class', () => {
    const focused = buildHighlightedHtml('x', { currentLine: 1, currentLineFocused: true });
    const blurred = buildHighlightedHtml('x', { currentLine: 1, currentLineFocused: false });
    expect(focused).toContain('kl-line-current"');
    expect(blurred).toContain('kl-line-current-unfocused');
  });

  it('an undecided deletion marks the return line red, inline and full-row', () => {
    const html = buildHighlightedHtml('keep\nreturn\nkeep', {
      pendingRemoved: new Set([2]),
      currentLine: 2,
      currentLineFocused: true,
    });
    const rows = html.split('\n');
    expect(rows[0]).not.toContain('kl-line-removed');
    expect(rows[1]).toContain('class="kl-line-removed kl-row-full"');
    expect(rows[1]).not.toContain('kl-line-current'); // red beats the caret
    expect(rows[2]).not.toContain('kl-line-removed');
  });

  it('a replacement line claims GREEN when its run also anchors a deletion', () => {
    // Sir, 2026-10-08: the anchor fix puts a replacement run's −N gutter
    // mark on the run's own (green) line. The line EXISTS with new content,
    // so green owns the row; the gutter carries the deletion. The old
    // precedence painted this line red and hid the AI's change.
    const html = buildHighlightedHtml('a\nB\nc', {
      pendingAdded: new Set([2]),
      pendingRemoved: new Set([2]),
    });
    const rows = html.split('\n');
    expect(rows[1]).toContain('class="kl-line-pending kl-row-full"');
    expect(rows[1]).not.toContain('kl-line-removed');
  });

  it('error and warning still beat the pending marks', () => {
    const html = buildHighlightedHtml('a\nb', {
      lineSeverities: new Map([[1, 'error' as const]]),
      pendingAdded: new Set([1]),
      pendingRemoved: new Set([2]),
    });
    const rows = html.split('\n');
    expect(rows[0]).toContain('class="kl-line-error"');
    expect(rows[1]).toContain('kl-line-removed');
  });

  it('keeps every tint an inline span around the line markup (drift law)', () => {
    const html = buildHighlightedHtml('[gcode_macro FOO]', {
      pendingAdded: new Set([1]),
      currentLine: 1,
    });
    // The class span WRAPS the section markup rather than replacing it.
    expect(html).toMatch(/^<span class="kl-line-pending kl-row-full">.*\[/);
  });
});

describe('buildHighlightedHtml — run-anchor markers (inline pairs, 2026-10-07)', () => {
  it('emits a zero-width keyed marker on the anchored line only', () => {
    const html = buildHighlightedHtml('a\nb\nc', { runAnchors: new Map([[2, '4:2+1-0']]) });
    const rows = html.split('\n');
    expect(rows[0]).toBe('a');
    expect(rows[1]).toBe('<span class="kl-run-anchor" data-run-key="4:2+1-0"></span>b');
    expect(rows[2]).toBe('c');
  });

  it('the marker rides INSIDE the tint wrapper when the line is tinted', () => {
    const html = buildHighlightedHtml('keep\nchanged', {
      pendingAdded: new Set([2]),
      runAnchors: new Map([[2, 'k1']]),
    });
    const row = html.split('\n')[1];
    expect(row.startsWith('<span class="kl-line-pending kl-row-full"><span class="kl-run-anchor" data-run-key="k1"></span>')).toBe(true);
  });

  it('escapes quotes in a run key (attribute safety)', () => {
    const html = buildHighlightedHtml('x', { runAnchors: new Map([[1, 'a"b\\c']]) });
    expect(html).toContain('data-run-key="a&quot;b\\c"');
  });

  it('adds no line boxes and leaves unanchored output byte-identical', () => {
    const text = 'a\nb\nc';
    expect(buildHighlightedHtml(text, { runAnchors: new Map() })).toBe(buildHighlightedHtml(text));
    const anchored = buildHighlightedHtml(text, { runAnchors: new Map([[1, 'k']]) });
    expect(anchored.split('\n')).toHaveLength(3);
    expect(anchored).not.toContain('display:');
    expect(anchored).not.toContain('position:');
  });
});

describe('buildHighlightedHtml — ghost rows (Sir, 2026-10-08)', () => {
  // Display rows: 1 [printer] / 2 GHOST 600 / 3 green 300 / 4 tail
  const DISPLAY = ['[printer]', 'max_velocity: 600', 'max_velocity: 300', 'x: 1'].join('\n');

  it('paints ghost rows as the red full-width ghost row', () => {
    const html = buildHighlightedHtml(DISPLAY, {
      ghostRows: new Set([2]),
      pendingAdded: new Set([3]),
    });
    const rows = html.split('\n');
    expect(rows[1].startsWith('<span class="kl-line-ghost kl-row-full">')).toBe(true);
    // The ghost's text still passes through the syntax renderer (token
    // spans ride inside the ghost tint; the !important red reaches them —
    // same law as .kl-line-pending).
    expect(rows[1].replace(/<[^>]+>/g, '')).toBe('max_velocity: 600');
    expect(rows[2].startsWith('<span class="kl-line-pending kl-row-full">')).toBe(true);
  });

  it('a ghost row outranks severity and current-line claims', () => {
    const html = buildHighlightedHtml(DISPLAY, {
      ghostRows: new Set([2]),
      lineSeverities: new Map([[2, 'error' as const]]),
      currentLine: 2,
    });
    const row = html.split('\n')[1];
    expect(row.startsWith('<span class="kl-line-ghost kl-row-full">')).toBe(true);
    expect(row).not.toContain('kl-line-error');
    expect(row).not.toContain('kl-line-current');
  });

  it('never places a run-anchor marker on a ghost row', () => {
    // A caller's re-key could hand an anchor to a ghost slot only through a
    // bug — the overlay refuses it, so the Keep/Undo pair can never measure
    // itself against a display fiction.
    const html = buildHighlightedHtml(DISPLAY, {
      ghostRows: new Set([2]),
      runAnchors: new Map([[2, 'k1']]),
    });
    const rows = html.split('\n');
    expect(rows[1]).not.toContain('kl-run-anchor');
    expect(rows[2]).not.toContain('kl-run-anchor');
  });

  it('is byte-identical with no ghost rows', () => {
    expect(buildHighlightedHtml(DISPLAY, { ghostRows: new Set() }))
      .toBe(buildHighlightedHtml(DISPLAY));
  });
});

describe('buildHighlightedHtml — G3: values, Jinja, gcode bodies', () => {
  // A real macro body: `gcode:` opens the block, members are INDENTED.
  // B2 law — insideGcodeBlock returns false at indent 0 (configCompletion),
  // so every fixture below is indented exactly like a real macro.
  const MACRO = ['[gcode_macro HOME_ALL]', 'gcode:', '  G28 ; home', '  G1 X10 Y10'].join('\n');

  it('paints a param value with the value token (key/sep unchanged)', () => {
    expect(buildHighlightedHtml('microsteps: 16')).toBe(
      '<span style="color: var(--color-syntax-key)">microsteps</span>' +
      '<span style="color: var(--color-text-secondary)">: </span>' +
      '<span style="color: var(--color-syntax-value)">16</span>',
    );
  });

  it('keeps Jinja inside a param value out of the jinja token (scope law, round-2 m5)', () => {
    // The param branch runs first: a value's Jinja stays the value color.
    expect(buildHighlightedHtml('run: {% if x %}')).toBe(
      '<span style="color: var(--color-syntax-key)">run</span>' +
      '<span style="color: var(--color-text-secondary)">: </span>' +
      '<span style="color: var(--color-syntax-value)">{% if x %}</span>',
    );
  });

  it('colors a {% … %} fallback line as ONE Jinja span', () => {
    expect(buildHighlightedHtml('{% if printer.idle_timeout.state == "Idle" %}')).toBe(
      '<span style="color: var(--color-syntax-jinja)">{% if printer.idle_timeout.state == "Idle" %}</span>',
    );
  });

  it('colors a {# … #} line as one Jinja span (the {# branch)', () => {
    expect(buildHighlightedHtml('{# a comment #}')).toBe(
      '<span style="color: var(--color-syntax-jinja)">{# a comment #}</span>',
    );
  });

  it('colors a {{ … }} interpolation as one Jinja span', () => {
    expect(buildHighlightedHtml('{{ my_var }}')).toBe(
      '<span style="color: var(--color-syntax-jinja)">{{ my_var }}</span>',
    );
  });

  it('colors an INDENTED gcode body: leading ws + command + ; tail', () => {
    const rows = buildHighlightedHtml(MACRO).split('\n');
    // The tail carries the space before ';' (the plan's ` ; home` pin);
    // the leading whitespace is an uncolored token (inline law: no padding,
    // no line boxes — plain text only).
    expect(rows[2]).toBe(
      '  <span style="color: var(--color-syntax-gcode)">G28</span>' +
      '<span style="color: var(--color-text-secondary)"> ; home</span>',
    );
    expect(rows[3]).toBe('  <span style="color: var(--color-syntax-gcode)">G1</span> X10 Y10');
  });

  it('renders {% if x %}G28{% endif %} as jinja/gcode/jinja in order', () => {
    const html = buildHighlightedHtml(['gcode:', '  {% if x %}G28{% endif %}'].join('\n'));
    expect(html.split('\n')[1]).toBe(
      '  <span style="color: var(--color-syntax-jinja)">{% if x %}</span>' +
      '<span style="color: var(--color-syntax-gcode)">G28</span>' +
      '<span style="color: var(--color-syntax-jinja)">{% endif %}</span>',
    );
  });

  it('renders a blank line inside a gcode block as the plain space fallback', () => {
    const rows = buildHighlightedHtml(['gcode:', '  G28', '', '  G1 X10'].join('\n')).split('\n');
    expect(rows[2]).toBe(' ');
    expect(rows[1]).toContain('var(--color-syntax-gcode)');
    expect(rows[3]).toContain('var(--color-syntax-gcode)');
  });

  it('slices ghost-split gcode tokens at the column — no re-coloring, no tearing', () => {
    const text = ['gcode:', '  G28 ; home'].join('\n');
    const unsplit = buildHighlightedHtml(text).split('\n')[1];
    // Cut BETWEEN tokens (col 5, the space before ';'): the halves minus the
    // ghost span rejoin to the unsplit markup byte-for-byte (the invariant).
    const clean = buildHighlightedHtml(text, { ghost: { line: 2, column: 5, text: 'X' } }).split('\n')[1];
    expect(clean.replace('<span class="kl-ghost">X</span>', '')).toBe(unsplit);
    // Cut MID-WORD (col 3, inside 'G28'): the remainder keeps its gcode
    // color — the legacy suffix re-render would have painted '28' plain.
    const mid = buildHighlightedHtml(text, { ghost: { line: 2, column: 3, text: 'X' } }).split('\n')[1];
    expect(mid).toContain('<span style="color: var(--color-syntax-gcode)">28</span>');
    // Text invariant: ghost span removed, tags stripped → the original line.
    expect(mid.replace('<span class="kl-ghost">X</span>', '').replace(/<[^>]+>/g, '')).toBe('  G28 ; home');
  });

  it('keeps the inGcode walk transparent across a ghost row', () => {
    // A removed frame line at indent 0 (a comment) would STOP the upward
    // walk and flip inGcode for every following line — the walk blanks
    // ghost rows (they are display fiction).
    const text = ['gcode:', '# removed frame line', '  G28 ; home', '  G1 X10 Y10'].join('\n');
    // Without ghost info the comment line stops the walk → the body renders plain.
    expect(buildHighlightedHtml(text).split('\n')[2]).toBe('  G28 ; home');
    const rows = buildHighlightedHtml(text, { ghostDisplayLines: [2], ghostRows: new Set([2]) }).split('\n');
    // The ghost row still paints red and keeps its text (!important law).
    expect(rows[1].startsWith('<span class="kl-line-ghost kl-row-full">')).toBe(true);
    expect(rows[1].replace(/<[^>]+>/g, '')).toBe('# removed frame line');
    // Lines below the ghost keep their gcode coloring.
    expect(rows[2]).toContain('var(--color-syntax-gcode)');
    expect(rows[3]).toContain('var(--color-syntax-gcode)');
  });

  it('escapes < and & inside gcode and Jinja tokens', () => {
    const rows = buildHighlightedHtml(['gcode:', '  G28 ; home <b> & more'].join('\n')).split('\n');
    expect(rows[1]).toContain('&lt;b&gt;');
    expect(rows[1]).toContain('&amp;');
    expect(buildHighlightedHtml('{% if a < b %}')).toBe(
      '<span style="color: var(--color-syntax-jinja)">{% if a &lt; b %}</span>',
    );
  });

  it('leaves a prose line outside any block plain (unchanged fallback)', () => {
    expect(buildHighlightedHtml('some prose here')).toBe('some prose here');
  });

  it('section/comment/include rendering is byte-identical (regression pin)', () => {
    // Case 9 of the plan: the legacy branches keep today's slice behavior.
    // Include headers render through the INCLUDE branch (fixed round-1 A-03:
    // it runs before the section branch), everything else is unchanged.
    expect(buildHighlightedHtml('# c\n[sec]\n[include x.cfg]')).toBe(
      '<span style="color: var(--color-text-secondary)"># c</span>\n' +
      '<span style="color: var(--color-syntax-section)">[sec]</span>\n' +
      '<span style="color: var(--color-syntax-include)">[include x.cfg]</span>',
    );
  });
});
