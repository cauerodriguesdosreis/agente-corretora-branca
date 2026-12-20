# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Agente de WhatsApp que atende e qualifica leads da Corretora Branca (crédito do Minha Casa Minha Vida pela Caixa). O README.md tem o contexto de negócio; as decisões estão em `docs/adr/`.

## Stack

Python 3.14, FastAPI, psycopg 3 (síncrono, chamado via `asyncio.to_thread`), PostgreSQL no Neon (produção) e `postgres:16` local/CI, YCloud (BSP do WhatsApp, com Coexistence no número principal), LLM por qualquer provedor com API compatível com a OpenAI (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`). Deploy no Render (free tier).

## Comandos

```bash
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
fastapi dev app/main.py                 # precisa de YCLOUD_WEBHOOK_SECRET e DATABASE_URL

# Testes. Sem DATABASE_URL_TEST, os testes de banco são pulados.
docker compose up -d                    # PostgreSQL de teste na porta 5433, dados em memória
DATABASE_URL_TEST=postgresql://postgres:postgres@localhost:5433/agente_teste pytest -v -rs
pytest tests/test_guardrails.py::test_nome -v   # um teste só

python scripts/criar_tabelas.py         # aplica db/schema.sql (idempotente)
python scripts/simular_ycloud.py        # manda um evento assinado para o servidor local
python scripts/smoke_llm.py             # confere o provedor da IA (tool call), sem banco nem WhatsApp
python scripts/simular_webhook.py URL   # mensagem assinada de um número liberado para URL/webhook/ycloud
```

Nunca aponte `DATABASE_URL_TEST` para o Neon: os testes apagam as tabelas. O CI (`.github/workflows/ci.yml`) roda `pytest -v -rs` com um service postgres.

## Arquitetura

Fluxo de um evento em `POST /webhook/ycloud` (`app/webhook.py`):

1. Assinatura HMAC da YCloud (`t=<ts>,s=<hmac>` sobre `"<ts>.<corpo cru>"`, tolerância de 5 min).
2. `app/eventos.py` transforma o JSON em `Mensagem`. Só dois tipos entram: mensagem do lead (`whatsapp.inbound_message.received`) e eco da corretora pelo app (`whatsapp.smb.message.echoes`). Histórico e sincronização de contatos do app ficam de fora por lista de permissão. `numero_empresa` guarda o lado da corretora ("to" na do lead, "from" no eco). O CPF no texto ou na legenda vira `[CPF removido]` já aqui (`remover_cpf`, de `app/privacidade.py`).
3. Kill switch (ADR 0007), antes da elegibilidade: `app/controle.py` reconhece `PARAR AGENTE`, `LIGAR AGENTE` e `STATUS AGENTE` (texto exato depois de normalizado, só mensagem de texto recebida, só de `ALERTA_NUMERO` ou `NUMEROS_LIBERADOS`, em qualquer modo). `repositorio.comandar` aplica na tabela `controle_agente` (uma linha, `id = 1`; o wamid do último comando barra o reenvio) e a confirmação fixa sai em background do `numero_empresa`. `LIGAR` e `STATUS` listam as conversas sem resposta (`repositorio.conversas_sem_resposta`: com o agente e última mensagem do lead, sem contar a `BOAS_VINDAS` de `app/prompts` como resposta; filtradas por `pode_responder`; `LIGAR` com o agente já ligado, como o `STATUS` ligado, só as paradas há mais de 5 min, `controle.parados`); no `LIGAR`, as de até 23 h desde a última mensagem do lead vão para `atendimento.retomar`, que chama `processar(..., retomada=True)` uma por vez, com 10 s entre elas, e põe a `DESCULPA` fixa antes da resposta só para quem não recebeu a boas-vindas (`Pendente.boas_vindas`). Na retomada, conversa que já teve resposta de verdade depois da última do lead (`Situacao.respondida`) não responde de novo, e `separar_novas` trata as mensagens de antes e de depois da boas-vindas como novas. Comando não grava lead, conversa nem mensagem e não chama a IA; de outro número, é mensagem comum.
4. `app/elegibilidade.py` (função pura) decide `PROCESSAR`, `SO_COM_CONVERSA` ou `IGNORAR` a partir de `AGENTE_MODO`, `NUMEROS_LIBERADOS`, `ALERTA_NUMERO` e dos números da empresa (`WHATSAPP_NUMERO_EMPRESA`, `ALERTA_REMETENTE`), todos pela `Configuracao`. Número da empresa é sempre `IGNORAR`; `ALERTA_NUMERO` fora dos liberados também.
5. `app/repositorio.py` grava lead, mensagem e conversa numa transação. `SO_COM_CONVERSA` confere a existência da conversa na mesma transação. O wamid é único: reenvio da YCloud volta `REPETIDA` e não mexe em nada. Eco muda a conversa para o estado `corretora` (o agente se cala até ser reativado).
6. `app/guardrails.py` tem as regras determinísticas: `check_inbound` (passagem para a corretora: nome sujo ou dívida, caso especial, MEI ou CNPJ do lead, pedido de falar com a corretora, documentos; negação antes do gatilho, como "não sou aposentado", não passa, e a restrição ou o nome sujo negado, como "não tenho nenhuma restrição no Serasa", sai do texto antes da busca por `_DENIED_RESTRICTION`, e o MEI negado, como "não sou MEI" ou "sem CNPJ", por `_DENIED_MEI`; "qual o CNPJ de vocês?" não passa), `check_outbound` (travas do documento 04) e `within_service_hours` (6h às 21h, São Paulo). Autônomo, informal, bico, aplicativo, negócio próprio sem MEI e renda comprovada por imposto de renda não passam: a IA pede os documentos (`consultar_documentos` com `Autonomo`), e a passagem vem no envio, pelo gatilho `documents`.

7. Mensagem do lead gravada agora (`SALVA`, não `REPETIDA`) num número que o modo deixa responder (`pode_responder`: `teste` e `observacao` só aos liberados, `producao` a todos) agenda `atendimento.processar` em `BackgroundTasks`; o 200 sai antes.
8. `app/atendimento.py`: espera 6 s; desiste se o agente está desligado (`situacao.agente_ligado`; sem a linha em `controle_agente`, desligado), se chegou mensagem mais nova do lead (a mais nova responde) ou se a conversa não está em `agente`; fora do horário manda só a boas-vindas fixa, uma vez por noite; senão chama `agent.respond` e confere tudo de novo antes de enviar.
9. `app/agent.py`: `check_inbound` → IA (`app/llm.py`, SDK da OpenAI apontado para `LLM_BASE_URL`, prompt de `app/prompts/sistema.md` sempre, últimas `LLM_MAX_HISTORY_MESSAGES` mensagens, padrão 30; `LLM_REASONING_EFFORT` opcional para modelo que raciocina, senão o raciocínio come os 500 tokens de saída e a resposta cortada não sai). Limite do provedor (429 ou pedido grande demais) vira `LimiteDoProvedor`: log com o motivo, nenhuma resposta ao lead, conversa continua com o agente → `check_outbound`. A IA também chama a ferramenta `passar_para_corretora` (`app/ferramentas.py`; motivos `visita_escolhida`, `insistiu_em_valor`, `irritado`, `sem_horario`; na visita, dia, horário e local conferidos com a agenda; no `sem_horario`, a `preferencia` do lead, curta, obrigatória; faltando, o erro volta para a IA perguntar); chamada válida encerra o turno sem nova chamada à IA. `consultar_documentos` devolve a lista do tipo de renda com as certidões (casado no civil e divorciado, para todo comprador); com `composicao_renda` `composta`, acrescenta a linha `Composicao` de `documentos.csv` (documentos de cada pessoa). `consultar_horarios_plantao` devolve cada local com o endereço de `enderecos_plantao.csv`; plantão da agenda sem endereço derruba a subida. A ferramenta `registrar_lead` (estagio, composicao_renda, vinculo, renda_bruta, regiao_atual, regiao_interesse; listas fechadas, renda numérica de 1 a 100000, região curta e sem 5 algarismos seguidos; sem campo de CPF, RG, documento, telefone ou status) só confere e devolve; o `Turno.lead` carrega os campos (a chamada mais nova vence) e o atendimento grava. Rodada só de `registrar_lead` não conta nas 2 rodadas (uma vez por turno); com texto junto, ou com `tool_choice` "none", o registro é aproveitado sem nova chamada e o texto é a resposta. Sem mensagem do agente nem da corretora no histórico, o primeiro balão é a `APRESENTACAO` fixa do código, fora do limite. Cada balão (separado por linha em branco, até 3) sai por `app/ycloud.py` (`sendDirectly`) e é gravado com autor `agente` e o wamid devolvido.
10. Ficha do lead: logo depois da IA, `repositorio.atualizar_lead` faz upsert só dos campos do `Turno.lead` (o telefone é o da conversa); falha vai para o log e não impede a resposta; no log, só os nomes dos campos. Passagem (ADR 0005), qualquer motivo, inclusive `rascunho_bloqueado`: `repositorio.passar_para_corretora` muda a conversa para `corretora` e grava `motivo_passagem` e `detalhe_passagem`; se ela já tinha assumido, devolve False e nada sai. Se passou, o lead vira `status = escalado` (`name_restriction`: `nutricao`, com `motivo_nutricao = restricao_nome`), pelo código e nunca pela IA, sem travar a ponte. Depois vai a ponte fixa do motivo, de `app/prompts/pontes.md` (validado na subida; a apresentação vem antes no primeiro contato), e por fim o alerta de `app/alerta.py` para `ALERTA_NUMERO`, enviado de `ALERTA_REMETENTE` (padrão `WHATSAPP_NUMERO_EMPRESA`; vazio ou igual ao destinatário, não envia), pelo modelo `alerta_passagem` aprovado pela Meta (nome do lead, número, motivo com a visita ou a preferência; `ycloud.enviar_modelo`), que chega fora da janela de 24 h; modelo recusado vai como texto livre. Falha na ponte ou no alerta vai para o log e não impede o outro.
11. Métricas (`app/metricas.py`): cada turno (atendimento que chega à IA ou à passagem de entrada; desistência antes disso não conta) roda `respond` dentro de `metricas.medir(consumo)`, uma `ContextVar` que o `to_thread` leva para a thread; `llm.ClienteChat.chamar` anota cada chamada (a recusada por limite também, com 0 tokens) e `agent` cada ferramenta. No `finally` do `processar`, `_registrar_turno` imprime a linha `Turno: resultado=... modelo=... chamadas_ia=... tokens_entrada=... tokens_saida=... latencia_ms=... ferramentas=... custo=...` com o número mascarado e grava em `turnos` (`repositorio.registrar_turno`, telefone completo). Resultado: `respondeu`, `passou`, `limite_do_provedor`, `erro` ou `descartado` (a IA custou e nada saiu). `latencia_ms` é a soma das chamadas à IA. Custo = tokens × `LLM_PRICE_INPUT_PER_MILLION`/`LLM_PRICE_OUTPUT_PER_MILLION` (opcionais, as duas ou nenhuma; sem elas, nulo). Falha na métrica vai para o log e nunca impede a resposta. A view `metricas_conversas` soma por conversa e traz `segundos_ate_primeira_resposta`, contados só das 6h às 21h de São Paulo (`segundos_no_horario`); a boas-vindas da noite não conta como resposta.
12. Kill switch no atendimento: antes da passagem e antes de cada balão (resposta, ponte, boas-vindas) o agente confere de novo se está ligado. Desligado durante a IA, nem passa (a conversa fica com o agente e entra na conta do `LIGAR AGENTE`); desligado no meio da ponte, o alerta sai mesmo assim.
13. Retomada da manhã (ADR 0007): qualquer evento assinado das 6h às 21h agenda `atendimento.retomar_de_manha`, depois da tarefa do próprio evento (as tarefas rodam em fila), se `falta_retomada_da_manha` (variável do processo, só economiza banco). Quem garante uma vez por dia é o `UPDATE` de `repositorio.marcar_retomada_da_manha` na coluna `controle_agente.retomada_da_manha`; `LIGAR` no horário também marca o dia. Desligado não marca. Ficam de fora quem o modo não deixa responder, quem passou de 23 h e quem escreveu há menos de 5 min com o próprio processamento já no horário. Sem evento, ninguém é respondido (não há relógio no plano grátis). Das 21h às 6h, `LIGAR` e `STATUS` dizem "a partir das 6h".

Nos testes, banco, IA, envio, alerta e relógio são trocados (a IA falsa que mede chama `metricas.anotar_chamada` como o `llm.py`): `repositorio.executar` por um falso que despacha pelo nome da função, `llm`/`enviar`/`alertar`/`agora`/`espera` por parâmetro, e `atendimento.processar` e `retomar_de_manha` por um registro nos testes da rota, com `webhook._agora` fixo (nunca o relógio real).

`evals/scenarios.yaml` define conversas no contrato do agente; `tests/test_evals.py` confere que os cenários batem com os guardrails e, com `LLM_API_KEY` no ambiente, roda o agente de verdade contra eles (no CI ficam pulados).

Variáveis validadas na subida (`app/main.py`, `lifespan`): valor ausente ou inválido derruba o servidor de propósito, para o Render manter a versão anterior no ar.

## Convenções

- Código, comentários, logs e mensagens de commit em português (o `guardrails.py` e o `test_evals.py` são em inglês por histórico; siga a língua do arquivo). Comentários explicam o porquê, não o quê.
- Um commit por etapa, com prefixo `feat:`, `fix:`, `test:`, `docs:` ou `ci:` (escopo opcional, ex.: `fix(guardrails):`).
- Nenhum segredo no código: tudo por variável de ambiente (`.env` local, ignorado pelo git).
- Logs sem texto de mensagem e sem número completo: use `mascarar()` de `app/elegibilidade.py`. Os testes conferem isso com `capsys`.
- Testes não dependem de serviço externo: banco falso via `monkeypatch` em `repositorio`, eventos reais da documentação da YCloud em `tests/exemplos_ycloud/` (fixture `evento` troca o número por um E.164 fictício).

## Regras que não mudam

- **Documento 04:** o agente nunca diz preço, desconto, condição de pagamento, promessa de aprovação de crédito (ou o que a Caixa libera) nem prazo de entrega. Perguntar ou falar de "valor" sem número é permitido (passo 1, ADR 0003).
- **Guardrails rodam fora da IA:** `check_inbound` antes de chamar o LLM e `check_outbound` antes de enviar. Um rascunho bloqueado nunca chega ao cliente. Não mova essas regras para o prompt.
- **A trava de elegibilidade vem antes de gravar:** nada de um número não elegível vai para o banco nem para o log (só tipo do evento e número mascarado).
- **Eco só atualiza conversa conhecida:** nunca cria lead nem conversa, nem para número liberado (barreira dupla: `decidir` e `salvar_mensagem`).
- **Arquivo do lead não entra no serviço (LGPD):** de imagem e documento só se leem o tipo e a legenda (`app/eventos.py`); nunca baixar o arquivo nem gravar link, id ou nome dele.
- **CPF digitado não fica em lugar nenhum (LGPD):** `remover_cpf` roda na leitura do evento, antes de gravar, e de novo em `agent._montar_chat`, que cobre mensagem gravada antes da regra. `000.000.000-00` e `000000000-00` saem sempre; 11 dígitos seguidos, só com os verificadores certos, para não apagar telefone com DDD. Texto novo do lead que entrar por outro caminho passa por ela antes do banco, da IA e do log.
- **Imposto de renda:** o agente nunca pede nem comenta a declaração (regra no prompt).
- **Kill switch no banco, não no prompt nem no Render:** `controle_agente` desligado (ou sem a linha) não deixa sair nenhum balão. Comando só de `ALERTA_NUMERO` ou `NUMEROS_LIBERADOS`, e o número de quem mandou fica só no banco (`atualizado_por`), nunca no log.
- Nunca descartar um lead (ADR 0004); passagem para a corretora com mensagem-ponte, nunca silêncio (ADR 0005). A ponte é texto fixo de `app/prompts/pontes.md`, nunca da IA; frases como "vou passar para a Corretora Branca" não voltam ao prompt.
