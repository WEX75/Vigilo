import React, { useEffect, useRef, useState } from 'react';
import { Stage, Layer, Rect, Line, Circle, Label, Tag, Text } from 'react-konva';
import { VIDEO_FEED_URL } from '../api';
import { STAGE_HEIGHT, STAGE_WIDTH } from '../mapping';
import {
  canClosePolygon,
  clampToStage,
  flattenPoints,
  labelAnchor,
  movePoint,
  polygonClick,
} from '../polygon';
import { useStore } from '../store';

const MIN_ZONE_SIZE = 5; // pixels; anything smaller is a click, not a drawing
const FALLBACK_IMAGE_URL = 'https://images.unsplash.com/photo-1554118811-1e0d58224f24?auto=format&fit=crop&w=640&q=80';
const VERTEX = 'varf'; // Konva name of the corner handles, so a click on one is not a new corner

const culoriZona = (esteInterzisa) => ({
  fill: esteInterzisa ? 'rgba(244, 63, 94, 0.25)' : 'rgba(56, 189, 248, 0.2)',
  stroke: esteInterzisa ? '#f43f5e' : '#38bdf8',
  text: esteInterzisa ? '#fb7185' : '#38bdf8',
});

const culoriDesen = (esteInterzisa) => ({
  fill: esteInterzisa ? 'rgba(244, 63, 94, 0.3)' : 'rgba(16, 185, 129, 0.3)',
  stroke: esteInterzisa ? '#f43f5e' : '#10b981',
});

function EtichetaZona({ x, y, nume, culoare }) {
  return (
    <Label x={x} y={y}>
      <Tag fill="#0f172a" cornerRadius={4} opacity={0.9} />
      <Text text={nume} fill={culoare} fontSize={13} fontStyle="bold" padding={5} />
    </Label>
  );
}

export default function VisionViewport() {
  const latime = STAGE_WIDTH;
  const inaltime = STAGE_HEIGHT;

  const zoneDesenate = useStore((state) => state.zoneDesenate);
  const adaugaZona = useStore((state) => state.adaugaZona);
  const stergeZona = useStore((state) => state.stergeZona);
  const connected = useStore((state) => state.connected);
  const connectionId = useStore((state) => state.connectionId);
  const areSemnal = useStore((state) => state.status.fps > 0);

  const [forma, setForma] = useState('dreptunghi'); // 'dreptunghi' | 'poligon'
  const [deseneaza, setDeseneaza] = useState(false);
  const [dreptunghi, setDreptunghi] = useState(null);
  const [puncte, setPuncte] = useState([]); // polygon corners in stage pixels
  const [poligonInchis, setPoligonInchis] = useState(false);
  const [cursor, setCursor] = useState(null); // where the next polygon edge would end
  const [numeZona, setNumeZona] = useState('');
  const [tipZona, setTipZona] = useState('normala'); // 'normala' | 'interzisa'
  const stageRef = useRef(null);
  const [conexiuneEsuata, setConexiuneEsuata] = useState(null);

  // A new connection gets a new attempt at the live feed.
  const folosesteFallback = !connected || conexiuneEsuata === connectionId;
  const esteInterzisaNoua = tipZona === 'interzisa';

  const handleMouseDown = (e) => {
    if (forma !== 'dreptunghi' || dreptunghi !== null) return;
    setDeseneaza(true);
    const poz = e.target.getStage().getPointerPosition();
    setDreptunghi({ x: poz.x, y: poz.y, width: 0, height: 0 });
  };

  // The drag is followed on the whole window, so a zone can be pulled right up to the edge of the image.
  useEffect(() => {
    if (!deseneaza) return undefined;

    const handleMouseMove = (e) => {
      const cadru = stageRef.current.container().getBoundingClientRect();
      const x = Math.min(Math.max(e.clientX - cadru.left, 0), latime);
      const y = Math.min(Math.max(e.clientY - cadru.top, 0), inaltime);
      setDreptunghi((drept) => ({ ...drept, width: x - drept.x, height: y - drept.y }));
    };
    const handleMouseUp = () => {
      setDeseneaza(false);
      setDreptunghi((drept) => (
        Math.abs(drept.width) < MIN_ZONE_SIZE || Math.abs(drept.height) < MIN_ZONE_SIZE ? null : drept
      ));
    };

    window.addEventListener('mousemove', handleMouseMove);
    window.addEventListener('mouseup', handleMouseUp);
    return () => {
      window.removeEventListener('mousemove', handleMouseMove);
      window.removeEventListener('mouseup', handleMouseUp);
    };
  }, [deseneaza, latime, inaltime]);

  const stergeDesen = () => {
    setDreptunghi(null);
    setPuncte([]);
    setPoligonInchis(false);
    setCursor(null);
  };

  const schimbaForma = (nouaForma) => {
    stergeDesen();
    setForma(nouaForma);
  };

  const handleClick = (e) => {
    if (forma !== 'poligon' || poligonInchis) return;
    // A click on a middle corner adds nothing; the first and the last one may close the polygon.
    const varf = e.target.name() === VERTEX ? e.target.getAttr('vertexIndex') : null;
    if (varf !== null && varf !== 0 && varf !== puncte.length - 1) return;
    const rezultat = polygonClick(puncte, e.target.getStage().getPointerPosition());
    setPuncte(rezultat.points);
    if (rezultat.closed) {
      setPoligonInchis(true);
      setCursor(null);
    }
  };

  const urmaresteCursorul = (e) => {
    if (forma !== 'poligon' || poligonInchis || puncte.length === 0) return;
    setCursor(e.target.getStage().getPointerPosition());
  };

  const mutaVarf = (index, e) => {
    setPuncte((curente) => movePoint(curente, index, e.target.position()));
  };

  const handleSalveazaZona = async () => {
    if (numeZona.trim() === '') {
      alert("Introdu un nume pentru zonă!");
      return;
    }

    let zona;
    if (forma === 'dreptunghi') {
      if (!dreptunghi) {
        alert("Desenează un dreptunghi (click și trage pe imagine)!");
        return;
      }
      zona = { nume: numeZona.trim(), tip: tipZona, coordonate: dreptunghi };
    } else {
      if (!poligonInchis || !canClosePolygon(puncte)) {
        alert("Desenează un poligon de cel puțin 3 puncte și închide-l (dublu-click sau click pe primul punct)!");
        return;
      }
      zona = { nume: numeZona.trim(), tip: tipZona, puncte };
    }

    if (await adaugaZona(zona)) {
      stergeDesen();
      setNumeZona('');
    }
  };

  const butonForma = (valoare, eticheta) => (
    <button
      type="button"
      onClick={() => schimbaForma(valoare)}
      aria-pressed={forma === valoare}
      className={`px-3 py-2 text-sm font-medium transition cursor-pointer ${
        forma === valoare ? 'bg-emerald-500 text-slate-950' : 'bg-slate-900 text-slate-300 hover:bg-slate-700'
      }`}
    >
      {eticheta}
    </button>
  );

  return (
    <div className="bg-slate-800 p-4 rounded-xl border border-slate-700 shadow-xl flex flex-col items-center gap-4">
      
      {/* Bara de control pentru zone */}
      <div className="w-full flex flex-wrap gap-2 justify-between items-center">
        <input 
          type="text" 
          placeholder="Nume zonă (ex: Intrare)" 
          value={numeZona}
          onChange={(e) => setNumeZona(e.target.value)}
          className="flex-1 min-w-[160px] bg-slate-900 text-slate-100 placeholder-slate-500 px-3 py-2 rounded-lg border border-slate-600 focus:outline-none focus:border-emerald-400 text-sm"
        />

        <select
          value={tipZona}
          onChange={(e) => setTipZona(e.target.value)}
          className="bg-slate-900 text-slate-100 px-3 py-2 rounded-lg border border-slate-600 focus:outline-none focus:border-emerald-400 text-sm"
        >
          <option value="normala">Zonă Normală</option>
          <option value="interzisa">Zonă Interzisă</option>
        </select>

        <div className="flex rounded-lg overflow-hidden border border-slate-600" role="group" aria-label="Formă zonă">
          {butonForma('dreptunghi', 'Dreptunghi')}
          {butonForma('poligon', 'Poligon')}
        </div>

        <div className="flex gap-2">
          <button 
            onClick={handleSalveazaZona} 
            className="bg-emerald-500 hover:bg-emerald-600 text-slate-950 font-semibold px-4 py-2 rounded-lg text-sm transition cursor-pointer"
          >
            Salvează
          </button>
          <button 
            onClick={stergeDesen} 
            className="bg-rose-500/20 hover:bg-rose-500/30 text-rose-400 border border-rose-500/40 font-medium px-3 py-2 rounded-lg text-sm transition cursor-pointer"
          >
            Anulează
          </button>
        </div>
      </div>

      {forma === 'poligon' && (
        <p className="w-full text-xs text-slate-400">
          {poligonInchis
            ? 'Poligon închis. Trage de puncte ca să le ajustezi, apoi Salvează.'
            : 'Click pentru fiecare colț. Dublu-click sau click pe primul punct închide zona (minim 3 puncte). Punctele se pot trage.'}
        </p>
      )}

      {/* Containerul video + canvas */}
      <div className="relative box-content rounded-lg overflow-hidden border border-slate-600 shadow-inner" style={{ width: latime, height: inaltime }}>
        <img 
          src={folosesteFallback ? FALLBACK_IMAGE_URL : `${VIDEO_FEED_URL}?c=${connectionId}`}
          onError={() => {
            if (!folosesteFallback) setConexiuneEsuata(connectionId);
          }}
          alt="Camera Feed" 
          className="absolute top-0 left-0 w-full h-full object-contain z-0 select-none"
        />
        
        <div className="absolute top-2 right-2 z-20 pointer-events-none">
          <span className={`text-[10px] font-bold uppercase px-2 py-0.5 rounded ${folosesteFallback || !areSemnal ? 'bg-slate-900/80 text-amber-400 border border-amber-500/30' : 'bg-rose-600 text-white'}`}>
            {folosesteFallback ? 'Offline • Imagine Test' : areSemnal ? '● LIVE' : 'Fără semnal'}
          </span>
        </div>

        <div className="absolute top-0 left-0 z-10 cursor-crosshair">
          <Stage 
            ref={stageRef}
            width={latime} 
            height={inaltime} 
            onMouseDown={handleMouseDown}
            onClick={handleClick}
            onMouseMove={urmaresteCursorul}
            onMouseLeave={() => setCursor(null)}
          >
            <Layer>
              {zoneDesenate.map((zona) => {
                const culori = culoriZona(zona.tip === 'interzisa');
                const eticheta = zona.puncte ? labelAnchor(zona.puncte) : zona.coordonate;
                return (
                  <React.Fragment key={zona.id}>
                    {zona.puncte ? (
                      <Line
                        points={flattenPoints(zona.puncte)}
                        closed
                        fill={culori.fill}
                        stroke={culori.stroke}
                        strokeWidth={2}
                      />
                    ) : (
                      <Rect
                        x={zona.coordonate.x}
                        y={zona.coordonate.y}
                        width={zona.coordonate.width}
                        height={zona.coordonate.height}
                        fill={culori.fill}
                        stroke={culori.stroke}
                        strokeWidth={2}
                      />
                    )}
                    <EtichetaZona x={eticheta.x} y={eticheta.y} nume={zona.nume} culoare={culori.text} />
                  </React.Fragment>
                );
              })}

              {dreptunghi && (
                <Rect
                  x={dreptunghi.x}
                  y={dreptunghi.y}
                  width={dreptunghi.width}
                  height={dreptunghi.height}
                  fill={culoriDesen(esteInterzisaNoua).fill}
                  stroke={culoriDesen(esteInterzisaNoua).stroke}
                  strokeWidth={2}
                />
              )}

              {puncte.length > 0 && (
                <Line
                  points={flattenPoints(cursor ? [...puncte, cursor] : puncte)}
                  closed={poligonInchis}
                  fill={poligonInchis ? culoriDesen(esteInterzisaNoua).fill : undefined}
                  stroke={culoriDesen(esteInterzisaNoua).stroke}
                  strokeWidth={2}
                  dash={poligonInchis ? undefined : [6, 4]}
                  listening={false}
                />
              )}

              {puncte.map((punct, index) => {
                const inchideAici = index === 0 && !poligonInchis && canClosePolygon(puncte);
                return (
                  <Circle
                    key={index}
                    name={VERTEX}
                    vertexIndex={index}
                    x={punct.x}
                    y={punct.y}
                    radius={inchideAici ? 8 : 5}
                    fill={inchideAici ? '#f8fafc' : culoriDesen(esteInterzisaNoua).stroke}
                    stroke="#0f172a"
                    strokeWidth={2}
                    draggable
                    dragBoundFunc={clampToStage}
                    onDragMove={(e) => mutaVarf(index, e)}
                    onMouseEnter={(e) => { e.target.getStage().container().style.cursor = 'move'; }}
                    onMouseLeave={(e) => { e.target.getStage().container().style.cursor = ''; }}
                  />
                );
              })}
            </Layer>
          </Stage>
        </div>
      </div>

      {/* Lista zonelor salvate cu buton de ștergere */}
      <div className="w-full flex flex-wrap items-center justify-between gap-2 pt-1">
        <p className="text-xs text-slate-400">
          * O persoană este în zonă când partea de jos a chenarului ei (picioarele) intră în zonă.
        </p>
        {zoneDesenate.length > 0 && (
          <div className="flex flex-wrap gap-1.5">
            {zoneDesenate.map((zona) => {
              const esteInterzisa = zona.tip === 'interzisa';
              return (
                <span 
                  key={zona.id} 
                  className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-medium border ${
                    esteInterzisa 
                      ? 'bg-rose-500/10 text-rose-300 border-rose-500/30' 
                      : 'bg-sky-500/10 text-sky-300 border-sky-500/30'
                  }`}
                >
                  {zona.nume}
                  <button
                    onClick={() => stergeZona(zona.id)}
                    title="Șterge zona"
                    className="hover:text-white font-bold ml-1 cursor-pointer"
                  >
                    ✕
                  </button>
                </span>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
