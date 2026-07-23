/** Interpola un valor t∈[0,1] en la escala azul→morado→amarillo→rojo */
export function colorScale(t: number): string {
  const stops: [number, [number, number, number]][] = [
    [0,    [30,  58,  95]],
    [0.3,  [124, 111, 205]],
    [0.65, [227, 179,  65]],
    [1,    [248,  81,  73]],
  ];
  let i = 0;
  while (i < stops.length - 2 && t > stops[i + 1][0]) i++;
  const [t0, c0] = stops[i];
  const [t1, c1] = stops[i + 1];
  const f = (t - t0) / (t1 - t0);
  const r = Math.round(c0[0] + (c1[0] - c0[0]) * f);
  const g = Math.round(c0[1] + (c1[1] - c0[1]) * f);
  const b = Math.round(c0[2] + (c1[2] - c0[2]) * f);
  return `rgb(${r},${g},${b})`;
}

export function el<T extends HTMLElement = HTMLElement>(id: string): T | null {
  return document.getElementById(id) as T | null;
}
