export interface LotteryMeta {
  name:        string;
  maxMain:     number;
  mainCount:   number;
  hasComp?:    boolean;
  hasRei?:     boolean;
  hasExtra?:   boolean;
  maxExtra?:   number;
  hasClave?:   boolean;
  isQuiniela?: boolean;   // La Quiniela: P1-P14 1/X/2 + P15 goles local/visitante
}

// Codificación interna de La Quiniela: signos 1=local, 2=empate(X), 3=visitante(2).
// En P15 los goles se guardan como 0,1,2,3 donde 3 representa M (3 o mas).
export const QL: Record<number, string> = { 1: '1', 2: 'X', 3: '2' };
export const QL_INV: Record<string, number> = { '1': 1, 'X': 2, '2': 3 };
export const QL_COLORS: Record<number, string> = {
  1: '#3fb950',   // verde — local
  2: '#e3b341',   // amarillo — empate
  3: '#f85149',   // rojo — visitante
};

export const LOTTERIES_META: Record<string, LotteryMeta> = {
  primitiva:  { name: 'La Primitiva',             maxMain: 49, mainCount: 6,  hasComp: true, hasRei: true  },
  euromillon: { name: 'EuroMillón',               maxMain: 50, mainCount: 5,  hasExtra: true, maxExtra: 12 },
  gordo:      { name: 'El Gordo de la Primitiva', maxMain: 54, mainCount: 5,  hasClave: true               },
  bonoloto:   { name: 'Bonoloto',                 maxMain: 49, mainCount: 6,  hasComp: true, hasRei: true  },
  quiniela:   { name: 'La Quiniela',              maxMain: 3,  mainCount: 15, isQuiniela: true             },
};
