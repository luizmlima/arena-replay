import {canBuffer} from './download.mjs';
/** @param {number|undefined} size @param {Pick<Navigator,'share'|'canShare'>|undefined} nav @param {boolean} secure */
export function canPrepareShare(size,nav,secure){return secure&&canBuffer(size)&&typeof nav?.share==='function'&&typeof nav?.canShare==='function';}
/** File-only payload: no order ID, URL or authorization token. @param {File} file */
export function sharePayload(file){return {files:[file]};}
/** @param {File} file @param {Pick<Navigator,'share'|'canShare'>} nav */
export function canShareFile(file,nav){try{return canPrepareShare(file.size,nav,true)&&nav.canShare(sharePayload(file));}catch{return false;}}
/** Call directly from a user gesture, never after a fetch. @param {File} file @param {Pick<Navigator,'share'|'canShare'>} nav */
export async function shareFile(file,nav){if(!canShareFile(file,nav))throw new Error('Este aparelho não permite compartilhar o vídeo pelo site. Salve o arquivo e compartilhe pelo aplicativo.');await nav.share(sharePayload(file));}
