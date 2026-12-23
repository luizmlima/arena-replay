# Auditoria de segurança — piloto local

Escopo: snapshot Git recebido após o endurecimento do MediaMTX. Revisão estática de rotas públicas, administração, pedidos, tickets, retenção, vídeo e frontend; testes ASGI em armazenamento temporário e testes de vídeo sintético. Não é uma certificação, um teste de invasão de infraestrutura real ou autorização para produção.

## Proteções existentes verificadas

- `backend/main.py`: preço calculado no servidor; valores em centavos; modo e cobertura validados; mínimo R$ 5 por pedido e R$ 50 por hora alinhada. Campos extras no pedido já eram rejeitados. A versão corrigida também rejeita extras em cotação e intervalos.
- `backend/orders.py`: token UUIDv4 com hash SHA-256 armazenado, comparação constante, SQL parametrizado, transação para idempotência. O identificador do pedido sozinho não autoriza consulta ou entrega.
- `backend/fulfillment.py`: tickets HMAC por pedido, arquivo e prazo, mais verificação de estado e expiração no servidor. URL assinada é credencial temporária, não DRM; qualquer portador de URL válida pode usá-la.
- `backend/main.py` + `video_worker/processor.py`: somente prévias com marca d'água incorporada aos pixels são servidas pelas rotas de prévia; sem rota de mídia original. Captura de tela e edição externa não são impedidas.
- `backend/admin_server.py`: serviço privado, hosts permitidos, verificação de origem para mutações, cookie HttpOnly/SameSite, sessão de 30 min e bloqueio de tentativas; não publicar no proxy público.
- `backend/public_security.py`: limites por origem e globais, concorrência, tamanho e tempo do corpo; modo público de ensaio bloqueia checkout e pagamentos simulados.

## Correções deste patch

1. Prévia antiga servida antes da limpeza física: reproduzido HTTP 200 após 24 h. GET agora rejeita por prazo de mtime, usando o mesmo TTL da manutenção, sem apagar na requisição.
2. Entradas não finitas, por exemplo NaN no timestamp, causavam HTTP 500 durante serialização do erro de validação. Handler comum devolve 422 sem ecoar conteúdo inválido, inclusive senhas e tokens malformados.
3. Data máxima podia estourar a soma de um dia no catálogo. Rejeitada antes de carregar o catálogo.
4. Campos extras em cotação e intervalos eram ignorados. Agora rejeitados explicitamente; preço e regras comerciais permanecem inalterados.
5. Prévia não tinha orçamento próprio de armazenamento. Admissão antes/depois do processamento: cache de prévias abaixo de 2 GiB e ao menos 10 GiB livres no filesystem. Valores provisórios para o Dell; não constituem quota rígida nem protegem integralmente outros escritores ou temporários. Não apaga gravações nem exportações pagas. Se faltar espaço, responde 503. Também impede escrita por pais symlink conhecidos.
6. Requisições de mídia aceitam apenas uma faixa de bytes, inclusive intervalos abertos e sufixos usuais. Rejeitam faixas multipart, múltiplos cabeçalhos e números excessivamente longos. Reduz amplificação por multipart, sem afirmar que existia uma CVE explorável na versão travada do Starlette.

## Pendências que impedem liberação comercial

- Retenção: `recorder/storage_manager.py::protected` mantém gravações vinculadas a pedidos `pending_payment` indefinidamente, além de pedidos pagos/fracassados que exigem recuperação. Um cliente pode criar pedidos nunca pagos e impedir a expiração dos originais. Definir prazo de pagamento, expiração segura e confirmação tardia/reconciliação antes de liberar checkout. Não alterar nesta revisão a retenção de pedidos ou contabilização financeira.
- Pagamentos: o protótipo não integra Mercado Pago. Não expor `ARENA_TEST_PAYMENTS=1`, nem por proxy; o modo público atual bloqueia toda compra. Produção requer verificação autenticada do provedor, valor/moeda/identificador esperados, idempotência, tratamento de notificações/reembolsos e separação dos bancos de teste e produção. Apenas desabilitar pagamentos de teste não transforma banco anterior em banco comercial.
- Recursos: orçamento de disco para exportações e gravações, política de filas, limites de subprocessos/tempo de FFmpeg e testes com saturação. O catálogo percorre manifests e pode chamar ffprobe; avaliar custo com sete dias de mídia. Limites atuais por processo e janela fixa não são defesa completa contra DoS. Definir proxy confiável, limites de conexões lentas e identidade real do cliente; não confiar em cabeçalhos arbitrários.
- Privacidade: URL de prévia é identificador de posse, não autenticação de jogador. Quem tem QR e acesso ao catálogo público pode selecionar gravações disponíveis; definir política de acesso, consentimento e privacidade antes da instalação. HTTPS e logs sem tokens/URLs assinadas são necessários.
- Isolamento: separar usuário de execução da conta sudo, permissões de dados, credenciais de câmeras, isolamento da rede e autenticação RTSP. Revisar firmware, Secure Boot e mitigação GDS com acesso físico. Validar com câmeras e HD reais; testes sintéticos não substituem essas medições.

## Validação

`tests/test_security_regression.py`: 19 casos, incluindo tentativas de preço zero/negativo, status forjado, moeda/duração, entradas não finitas, ausência de eco de segredos, prazo de prévia, range HTTP, orçamento de prévia, symlink e acesso cruzado.

Na sandbox: 210 testes Python aprovados (inclui os 19 novos), 68 testes JavaScript aprovados. Python 3.13.5, FastAPI 0.128.2, Starlette 0.50.0, Pydantic 2.13.5, pytest 9.0.2; essas versões não são as do uv.lock. Reexecutar na instalação com dependências travadas antes de commit e implantação. Não foi executado build TypeScript nem teste de carga real nesta revisão. Nenhum pacote novo.

```sh
uv run --locked python -m pytest -q
(cd frontend && npm test && npm run build)
```
