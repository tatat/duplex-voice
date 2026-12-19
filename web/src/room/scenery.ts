// How the room looks: an isometric floor and walls, the furniture on it, and the creature. Drawn once, as SVG
// source; what moves afterwards is moved by scene.ts.

export const ROOM_W = 680, ROOM_H = 400;
const TW = 56, TH = 28, OX = 340, OY = 150; // a floor tile's width and height on screen, and where tile (0, 0) is

type Point = [number, number];
type Colours = [top: string, left: string, right: string];

/** Where tile (i, j) is on screen, h above the floor. */
export const iso = (i: number, j: number, h = 0): Point => [OX + (i - j) * TW / 2, OY + (i + j) * TH / 2 - h];

export function svg<K extends keyof SVGElementTagNameMap>(tag: K, attrs: Record<string, string> = {}, html = ""): SVGElementTagNameMap[K] {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  if (html) el.innerHTML = html;
  return el;
}

const poly = (points: Point[], fill: string, id?: string): string =>
  `<polygon${id ? ` id="${id}"` : ""} points="${points.map((q) => q.map(Math.round).join(",")).join(" ")}" fill="${fill}"/>`;

// A box standing on the floor: tiles i..i+w by j..j+d, h high, its bottom z above the floor. Colours: top, left face, right face.
function box(i: number, j: number, w: number, d: number, h: number, [top, left, right]: Colours, z = 0, id?: string): string {
  const t = z + h;
  return poly([iso(i, j + d, z), iso(i + w, j + d, z), iso(i + w, j + d, t), iso(i, j + d, t)], left)
    + poly([iso(i + w, j + d, z), iso(i + w, j, z), iso(i + w, j, t), iso(i + w, j + d, t)], right)
    + poly([iso(i, j, t), iso(i + w, j, t), iso(i + w, j + d, t), iso(i, j + d, t)], top, id);
}

/** The room without the creature, and the furniture, each with how deep in the room it stands. */
export function scenery(): { base: string; things: { depth: number; html: string }[] } {
  const WOOD: Colours = ["#C9A577", "#A0784E", "#8A6640"], BLUE: Colours = ["#A9BEDC", "#8FA7C9", "#7E97BC"], STEEL: Colours = ["#E4E1D8", "#C9C6BC", "#B4B2A9"];
  let floor = poly([iso(0, 0), iso(8, 0), iso(8, 8), iso(0, 8)], "#D9B98F");
  for (let k = 1; k < 8; k++) {
    for (const [a, b] of [[iso(k, 0), iso(k, 8)], [iso(0, k), iso(8, k)]] as [Point, Point][]) {
      floor += `<line x1="${a[0]}" y1="${a[1]}" x2="${b[0]}" y2="${b[1]}" stroke="#C9A577" stroke-width="0.5"/>`;
    }
  }
  const mullion: [Point, Point] = [iso(3.7, 0, 51), iso(3.7, 0, 102)];
  const base = poly([iso(0, 0), iso(0, 8), iso(0, 8, 130), iso(0, 0, 130)], "#EADFCF")
    + poly([iso(0, 0), iso(8, 0), iso(8, 0, 130), iso(0, 0, 130)], "#F3E9DC")
    + floor
    + poly([iso(3, 0, 45), iso(4.4, 0, 45), iso(4.4, 0, 108), iso(3, 0, 108)], "#9C7B55")
    + poly([iso(3.12, 0, 51), iso(4.28, 0, 51), iso(4.28, 0, 102), iso(3.12, 0, 102)], "#BFDDF2")
    + `<line x1="${mullion[0][0]}" y1="${mullion[0][1]}" x2="${mullion[1][0]}" y2="${mullion[1][1]}" stroke="#9C7B55" stroke-width="3"/>`
    + poly([iso(0, 5, 60), iso(0, 6.3, 60), iso(0, 6.3, 100), iso(0, 5, 100)], "#FFFFFF")
    + poly([iso(0, 5.15, 66), iso(0, 6.15, 66), iso(0, 6.15, 94), iso(0, 5.15, 94)], "#97C459")
    + poly([iso(3, 4), iso(6.2, 4), iso(6.2, 7.2), iso(3, 7.2)], "#E8CFA8")
    + poly([iso(3.3, 4.3), iso(5.9, 4.3), iso(5.9, 6.9), iso(3.3, 6.9)], "#F0C9A8");
  const plant = iso(7.55, 0.45, 30);
  // The furniture, each with how deep in the room it stands (i + j of its middle): the creature is drawn between them by its own.
  const things = [
    { depth: 1.6, html: box(0, 0, 1, 2.2, 36, STEEL) + box(0.3, 0.7, 0.45, 0.45, 12, ["#F0997B", "#D85A30", "#993C1D"], 36) },
    // The boxes of one piece of furniture do not run into each other, and are listed from the back of the room to the front.
    { depth: 3.6, html: box(0, 2.8, 0.08, 1.5, 78, WOOD) + box(0.08, 2.8, 0.42, 0.08, 78, WOOD)
      + box(0.08, 2.88, 0.42, 1.34, 4, WOOD) + box(0.1, 3.0, 0.35, 0.5, 14, ["#5DCAA5", "#5DCAA5", "#1D9E75"], 4)
      + box(0.08, 2.88, 0.42, 1.34, 4, WOOD, 26) + box(0.1, 3.5, 0.35, 0.4, 16, ["#F5C4B3", "#F0997B", "#D85A30"], 30)
      + box(0.08, 2.88, 0.42, 1.34, 4, WOOD, 52) + box(0.1, 2.95, 0.35, 0.25, 14, ["#D4537E", "#D4537E", "#993556"], 56)
      + box(0.1, 3.3, 0.35, 0.35, 12, ["#7F77DD", "#7F77DD", "#534AB7"], 56)
      + box(0.08, 4.22, 0.42, 0.08, 78, WOOD) + box(0, 2.8, 0.5, 1.5, 4, WOOD, 78) },
    { depth: 6.1, html: box(0, 4.6, 0.35, 2.2, 34, BLUE) + box(0.35, 4.6, 0.75, 0.3, 22, BLUE) + box(0.35, 4.9, 0.75, 1.6, 14, BLUE)
      + box(0.45, 5.6, 0.4, 0.5, 8, ["#F5C4B3", "#F0997B", "#D85A30"], 14) + box(0.35, 6.5, 0.75, 0.3, 22, BLUE) },
    { depth: 6.5, html: box(5, 0, 2, 1, 26, WOOD) + box(5.55, 0.25, 0.8, 0.5, 2, ["#888780", "#5F5E5A", "#444441"], 26)
      + box(5.55, 0.2, 0.8, 0.08, 18, ["#5F5E5A", "#5F5E5A", "#444441"], 28)
      + poly([iso(5.6, 0.28, 31), iso(6.3, 0.28, 31), iso(6.3, 0.28, 44), iso(5.6, 0.28, 44)], "#888780", "room-screen") },
    { depth: 8.0, html: box(7.3, 0.2, 0.5, 0.5, 16, ["#B4B2A9", "#888780", "#5F5E5A"])
      + `<ellipse cx="${plant[0]}" cy="${plant[1] - 6}" rx="16" ry="20" fill="#639922"/><ellipse cx="${plant[0] - 6}" cy="${plant[1] - 22}" rx="10" ry="13" fill="#97C459"/>` },
  ];
  return { base, things };
}

export const CREATURE = `
<ellipse class="shadow" cx="0" cy="0" rx="15" ry="5" fill="#000" opacity="0.15"/>
<g class="hop"><g class="body">
  <ellipse cx="-7" cy="-2" rx="5" ry="3" fill="#8FBF6A"/><ellipse cx="7" cy="-2" rx="5" ry="3" fill="#8FBF6A"/>
  <path d="M-20 -14 Q-21 -38 0 -39 Q21 -38 20 -14 Q19 -2 0 -2 Q-19 -2 -20 -14 Z" fill="#CDEBB5" stroke="#8FBF6A" stroke-width="1.2"/>
  <ellipse cx="-12" cy="-28" rx="5" ry="3" fill="#FFFFFF" opacity="0.6"/>
  <path class="sprout" d="M0 -39 Q1 -46 0 -50" fill="none" stroke="#639922" stroke-width="2" stroke-linecap="round"/>
  <path d="M0 -49 Q-9 -56 -12 -49 Q-6 -45 0 -49 Z" fill="#97C459"/><path d="M0 -50 Q8 -59 12 -52 Q7 -47 0 -50 Z" fill="#639922"/>
  <g class="face">
    <ellipse cx="-11" cy="-17" rx="3.5" ry="2" fill="#F4C0D1"/><ellipse cx="13" cy="-17" rx="3.5" ry="2" fill="#F4C0D1"/>
    <ellipse class="eye" cx="-5" cy="-22" rx="1.9" ry="2.8" fill="#2C2C2A"/><ellipse class="eye" cx="7" cy="-22" rx="1.9" ry="2.8" fill="#2C2C2A"/>
    <ellipse class="mouth" cx="1" cy="-15" rx="2" ry="0.8" fill="#72243E"/>
  </g>
  <rect class="book" x="9" y="-16" width="12" height="9" rx="1" fill="#D4537E" visibility="hidden"/>
  <rect class="cup" x="12" y="-15" width="8" height="8" rx="2" fill="#FFFFFF" stroke="#888780" visibility="hidden"/>
</g></g>
<text class="zzz" x="12" y="-56" font-size="13" fill="#5F5E5A" visibility="hidden">z z</text>`;
