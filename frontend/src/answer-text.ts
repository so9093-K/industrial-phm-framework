/** Show bold phrases and measured values without interpreting the rest as markup. */
const EMPHASIS = /\*\*([^*\n]+)\*\*|[+-]?\d[\d,]*(?:\.\d+)?\s?(?:g|V|A|Hz|kW|kVA|kVar|%|배)(?![A-Za-z])/g;

export type AnswerPart = {text: string; emphasis: boolean};

// 모델이 가끔 화살표·곱셈을 수식 기호로 쓴다('98.8 $\\rightarrow$ 185 A'). 화면의 기호로 바꿔 그린다.
const SYMBOLS: Array<[RegExp, string]> = [[/\$?\\(?:long)?rightarrow\$?|\$?\\to\$?(?![a-z])/g, "→"], [/\$?\\times\$?/g, "×"]];

export function answerParts(raw: string): AnswerPart[] {
  const text = SYMBOLS.reduce((out, [pattern, symbol]) => out.replace(pattern, symbol), raw);
  const parts: AnswerPart[] = [];
  let at = 0;
  for (const match of text.matchAll(EMPHASIS)) {
    if (match.index > at) parts.push({text: text.slice(at, match.index), emphasis: false});
    parts.push({text: match[1] ?? match[0], emphasis: true});
    at = match.index + match[0].length;
  }
  if (at < text.length) parts.push({text: text.slice(at), emphasis: false});
  return parts;
}

/** 답의 모양: 첫 줄(질문에 대한 답), 근거 목록, 할 일. 한 문단으로 그리면 판단·근거·할 일이 섞여
 * 메모처럼 읽혔다. 모델이 나눈 대로 그린다: 빈 줄로 나눈 덩어리 가운데 첫 덩어리가 아닌 곳의 여러 줄과
 * '- ' 줄은 목록이다. 그 밖의 표시는 해석하지 않는다. */
export type AnswerBlock = {kind: "lead" | "para" | "list"; lines: AnswerPart[][]};
const LIST_ITEM = /^\s*(?:[-•*]|\d+[.)])\s+/;

export function answerBlocks(text: string): AnswerBlock[] {
  const blocks: AnswerBlock[] = [];
  const groups = text.split(/\n\s*\n/).map(group => group.split("\n").map(line => line.trim()).filter(Boolean)).filter(group => group.length);
  groups.forEach((lines, index) => {
    const listed = lines.length > 1 && index > 0;
    for (const line of lines) {
      if (listed || LIST_ITEM.test(line)) {
        const item = answerParts(line.replace(LIST_ITEM, ""));
        const last = blocks.at(-1);
        if (last?.kind === "list") last.lines.push(item);
        else blocks.push({kind: "list", lines: [item]});
      } else blocks.push({kind: "para", lines: [answerParts(line)]});
    }
  });
  // 첫 줄은 답이다. 뒤에 근거나 할 일이 이어질 때만 따로 돋보이게 한다.
  if (blocks.length > 1 && blocks[0].kind === "para") blocks[0] = {...blocks[0], kind: "lead"};
  return blocks;
}

/** Whether an answer's analysis link says something new: the same screen is not offered twice in a row. */
export function freshLink<T extends {analysis?: string | null}>(thread: T[], index: number): boolean {
  const own = thread[index]?.analysis;
  return !!own && thread[index - 1]?.analysis !== own;
}
