import { getIndentUnit } from "@codemirror/language";
import { countColumn, RangeSetBuilder, type EditorState } from "@codemirror/state";
import { Decoration, EditorView, ViewPlugin, type DecorationSet, type ViewUpdate } from "@codemirror/view";

// Limits how far a run of blank lines is followed past the visible lines.
const maxBlankRun = 500;

function readIndent(state: EditorState, number: number) {
  const { text } = state.doc.line(number);
  const end = text.search(/[^ \t]/);
  return { blank: end < 0, columns: countColumn(text, state.tabSize, end < 0 ? text.length : end) };
}

function nearestIndent(state: EditorState, number: number, step: 1 | -1) {
  for (let count = 0; count < maxBlankRun; count++, number += step) {
    if (number < 1 || number > state.doc.lines) break;
    const { blank, columns } = readIndent(state, number);
    if (!blank) return columns;
  }
  return 0;
}

function drawGuides({ state, viewportLineBlocks }: EditorView) {
  const unit = getIndentUnit(state);
  const builder = new RangeSetBuilder<Decoration>();
  let previous = 0;
  let blankRun: number | null = null;
  for (const { from } of viewportLineBlocks) {
    const { number } = state.doc.lineAt(from);
    const indent = readIndent(state, number);
    let { columns } = indent;
    if (!indent.blank) blankRun = null;
    else {
      // A blank line has no indentation of its own, so it takes the block around it.
      if (blankRun === null || number !== previous + 1) {
        const above = nearestIndent(state, number - 1, -1);
        const below = nearestIndent(state, number + 1, 1);
        blankRun = Math.min(below, above < below ? above + unit : below);
      }
      columns = Math.max(columns, blankRun);
    }
    previous = number;
    if (columns) {
      builder.add(from, from, Decoration.line({
        class: "cm-indentGuides", attributes: { style: `--indent-columns: ${columns}; --indent-unit: ${unit}` },
      }));
    }
  }
  return builder.finish();
}

export const indentGuides = ViewPlugin.fromClass(class {
  decorations: DecorationSet;

  constructor(view: EditorView) {
    this.decorations = drawGuides(view);
  }

  update({ view, state, startState, geometryChanged, viewportChanged }: ViewUpdate) {
    // Unfolding shows new lines without moving the viewport, but it does change the geometry.
    if (geometryChanged || viewportChanged || state.tabSize !== startState.tabSize || getIndentUnit(state) !== getIndentUnit(startState)) {
      this.decorations = drawGuides(view);
    }
  }
}, { decorations: (plugin) => plugin.decorations });
