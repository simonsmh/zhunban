import type { NewsEventItem } from "./types";

export type Headline = { item: NewsEventItem; related?: NewsEventItem };

export function sourceLabel(name: string) {
  return name.replace(/ 7×24(?: 快讯)?$/, "");
}

export function sourceCount(item: NewsEventItem) {
  return new Set(item.origins.map(origin => sourceLabel(origin.name))).size || 1;
}

// Only single-source, self-contained wire headlines. An extra sentence in a
// summary may carry another issuer, a correction or a second set of figures.
function plainHeadline(item: NewsEventItem) {
  return item.priority === 2 && item.event_type === "CATALYST_NEWS" &&
    !item.important && !item.risk_tags.length && !item.stock_code && !item.stock_name &&
    item.origins.length === 1 && (!item.summary || item.summary.trim() === item.title.trim());
}

function text(title: string) {
  return title.trim().replace(/。$/, "").replace(/：/g, ":")
    .replace(/([\u4e00-\u9fff])[\s，,]+(?=[\u4e00-\u9fff])/g, "$1");
}

// The quote must match in full. Only the source attribution or the speaker's
// longer job title may differ, never any part of the statement itself.
function sameQuote(a: string, b: string) {
  const attribution = /^据[\u4e00-\u9fff]{2,16}:(?=.{18})/;
  if (a.replace(attribution, "") === b.replace(attribution, "")) return true;
  const speaker = /^([\u4e00-\u9fff·]{3,16}):(.{18,})$/;
  const x = speaker.exec(a), y = speaker.exec(b);
  return !!x && !!y && x[2] === y[2] && (x[1].endsWith(y[1]) || y[1].endsWith(x[1]));
}

// Two independent quantities are required. The leading price may move within
// the sentence, but its amount, unit, the action and the remaining figures
// must all be identical. Permit a longer company name, never a changed verb.
function sameFigures(a: string, b: string) {
  const price = /^([^\d]{4,30}?)(?:以|总?价值)(\d+(?:\.\d+)?(?:万亿|亿|万)?(?:[\u4e00-\u9fff]?元|人民币|英镑))的?([^\d]+\d.+)$/;
  const x = price.exec(a), y = price.exec(b);
  if (!x || !y || x[2] !== y[2]) return false;
  if (Math.abs(x[3].length - y[3].length) > 4 || !(x[3].endsWith(y[3]) || y[3].endsWith(x[3]))) return false;
  const left = x[1] + x[3], right = y[1] + y[3];
  if (left === right) return true;
  const [short, long] = left.length < right.length ? [left, right] : [right, left];
  let i = 0;
  while (i < short.length && short[i] === long[i]) i++;
  const end = i + long.length - short.length;
  return i >= 4 && short.length - i >= 12 && short.slice(i) === long.slice(end) &&
    /^[\u4e00-\u9fff]{0,2}(?:有限)?(?:公司|集团)$/.test(long.slice(i, end));
}

function related(a: NewsEventItem, b: NewsEventItem) {
  if (!plainHeadline(a) || !plainHeadline(b) || sourceLabel(a.source_name) === sourceLabel(b.source_name) ||
      a.published_at.slice(0, 10) !== b.published_at.slice(0, 10)) return false;
  const gap = Date.parse(a.published_at) - Date.parse(b.published_at);
  if (!(gap >= 0 && gap <= 120_000)) return false;
  const x = text(a.title), y = text(b.title);
  const uncertain = /未|不|拟|预计|否认|澄清|取消|撤销|终止|暂停|修订|修正|更正/;
  const financial = /上调|下调|同比|环比|财报|年报|季报|营收|净利|亏损|涨|跌|[+＋%％−-]/;
  if ([x, y].some(s => s.length < 16 || uncertain.test(s) || financial.test(s))) return false;
  return sameQuote(x, y) || sameFigures(x, y);
}

// Adjacent pairs only. Never change the feed, reorder it or infer a third
// match through another report. Both original event IDs remain addressable.
export function groupHeadlines(items: NewsEventItem[]): Headline[] {
  const rows: Headline[] = [];
  for (let i = 0; i < items.length; i++) {
    const item = items[i], next = items[i + 1];
    if (next && related(item, next)) {
      rows.push({ item, related: next });
      i++;
    } else rows.push({ item });
  }
  return rows;
}
