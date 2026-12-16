export type TunerControls = {
  kind: string; peak: number; roi: number[]; trials: number;
  reference_seconds: number; trial_seconds: number; validation_seconds: number;
  reference_net: number; trial_net: number; validation_net: number;
  shape_enabled?: boolean; auto_roi?: boolean; auto_roi_max_width?: number;
}
const timeKeys=['reference_seconds','trial_seconds','validation_seconds','reference_net','trial_net','validation_net'] as const
const key=(board:string,channel:number)=>`lunadaq:tuner-controls:v1:${board}/${channel}`
export function validControls(value: unknown): value is TunerControls {
  const t=value as TunerControls|null
  return !!t&&['adaptive','joint'].includes(t.kind)&&Number.isFinite(t.peak)&&Array.isArray(t.roi)&&t.roi.length===2&&t.roi.every(Number.isFinite)&&0<t.roi[0]&&t.roi[0]<t.peak&&t.peak<t.roi[1]&&t.roi[1]<32768&&Number.isInteger(t.trials)&&t.trials>0&&t.trials<=200&&timeKeys.every(k=>Number.isFinite(t[k])&&t[k]>0)
}
export function readControls(board:string,channel:number): TunerControls|null {
  try {const value=JSON.parse(localStorage.getItem(key(board,channel))??'null');return validControls(value)?value:null}catch{return null}
}
export function saveControls(board:string,channel:number,value:TunerControls) {
  if(!validControls(value))return
  // Deliberately exclude hardware values, parameter bounds and authentication.
  const clean:TunerControls={kind:value.kind,peak:value.peak,roi:value.roi,trials:value.trials,reference_seconds:value.reference_seconds,trial_seconds:value.trial_seconds,validation_seconds:value.validation_seconds,reference_net:value.reference_net,trial_net:value.trial_net,validation_net:value.validation_net,shape_enabled:value.shape_enabled,auto_roi:value.auto_roi,auto_roi_max_width:value.auto_roi_max_width}
  try{localStorage.setItem(key(board,channel),JSON.stringify(clean))}catch{}
}
