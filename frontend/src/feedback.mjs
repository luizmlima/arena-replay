// Do not display raw server details, URLs, tokens or exception messages to customers.
const fallback = {
  courts: 'Não foi possível carregar as quadras. Tente novamente.',
  recordings: 'Não foi possível consultar as gravações. Tente novamente.',
  quote: 'Não foi possível calcular o preço. Tente novamente.',
  preview: 'Não foi possível preparar a prévia. Tente novamente.',
  order: 'Não foi possível consultar o pedido. Tente novamente sem criar outro pedido.',
  payment: 'Não foi possível confirmar o pagamento de teste. Consulte o pedido novamente.',
  files: 'Não foi possível consultar os arquivos. Atualize o pedido e tente novamente.',
  storage: 'Não foi possível salvar o pedido neste navegador. Verifique o armazenamento do site.',
};
/** @param {unknown} error @param {keyof typeof fallback} context */
export function friendlyError(error, context) {
  if (error instanceof TypeError) return 'Não foi possível conectar. Verifique sua internet e tente novamente.';
  const message = error instanceof Error ? error.message : '';
  const status = Number(message.match(/^(\d{3}):/)?.[1]);
  if (status === 429) return 'O sistema está preparando outra solicitação. Aguarde um instante e tente novamente.';
  if (status === 410 || (context === 'files' && message === 'Prazo de download encerrado.')) return 'O prazo para baixar este vídeo terminou.';
  if (status === 404 && context === 'order') return 'Pedido não encontrado ou acesso indisponível neste navegador.';
  if (status === 404 && context === 'recordings') return 'Esta quadra não está disponível. Escolha outra quadra ou tente novamente.';
  if (status === 422 && (context === 'quote' || context === 'preview' || context === 'order')) return 'Este horário ou trecho não está disponível. Confira sua seleção e tente novamente.';
  if (status === 409 && context === 'order') return 'Não foi possível confirmar o pedido com esta seleção. Consulte o pedido salvo antes de tentar novamente.';
  return fallback[context];
}
/** @param {boolean} loading @param {string} error @param {number} count */
export function contentState(loading, error, count) {
  if (loading) return 'loading';
  if (error) return 'error';
  return count > 0 ? 'ready' : 'empty';
}
// Preserve actionable, known transfer errors, but not browser/OS exception details.
const downloadMessages = new Set([
  'Tamanho do arquivo indisponível.',
  'Link indisponível ou expirado. Renove os links e tente novamente.',
  'Não foi possível iniciar o download. Tente novamente.',
  'Resposta de vídeo inválida.',
  'O tamanho do vídeo mudou. Renove os links.',
  'Este navegador não oferece transferência incremental. Use o download do navegador.',
  'Arquivo maior que o informado pelo servidor.',
  'Transferência incompleta. Tente novamente.',
  'Use o download do navegador.',
]);
/** @param {unknown} error */
export function downloadError(error) {
  if (error instanceof TypeError) return 'A transferência falhou. Verifique sua conexão e tente novamente.';
  if (error instanceof Error && downloadMessages.has(error.message)) return error.message;
  if (error instanceof Error && error.name === 'QuotaExceededError') return 'Espaço insuficiente no aparelho. Libere espaço e tente novamente.';
  return 'Não foi possível baixar ou salvar o vídeo. Tente novamente ou use o download do navegador.';
}
