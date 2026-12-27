# Agente de IA da Branca

[Read in English](README.md)

Um agente de WhatsApp que atende e qualifica leads da **Branca Imóveis**, corretora de imóveis em São Paulo, para que ela dedique o tempo a visitas e clientes qualificados, e não às primeiras respostas.

**Status (dez/2026):** o agente do v1 está pronto e publicado no Render. Ele só foi testado no WhatsApp com números liberados; ainda não conversou com leads reais. A conexão do número principal da corretora (Coexistence do WhatsApp) e o piloto estão previstos para **janeiro de 2027**.

## Destaques

- **Avaliação do agente (evals):** 51 conversas sintéticas em [`evals/scenarios.yaml`](evals/scenarios.yaml). O CI confere todas contra os guardrails e roda as 12 que não precisam do modelo; as outras 39 rodam contra o modelo real quando há uma chave de API configurada.
- **Guardrails fora do LLM:** regras em Python puro, em [`app/guardrails.py`](app/guardrails.py), conferem a mensagem do lead antes de o modelo ser chamado e o rascunho do modelo antes do envio.
- **Métricas por turno e por conversa:** tokens, latência do modelo, ferramentas, resultado e custo estimado de cada turno, somados por conversa em uma view SQL ([`app/metricas.py`](app/metricas.py), [`db/schema.sql`](db/schema.sql)).
- **Uso de ferramentas (tool calling):** seis ferramentas em [`app/ferramentas.py`](app/ferramentas.py) para consultar regiões, documentos e horários de visita, enviar a explicação do programa, registrar os dados do lead e passar a conversa para a corretora. O código valida os argumentos de cada chamada.

## Por onde começar a ler

- [`app/guardrails.py`](app/guardrails.py): o que o agente nunca pode dizer e quando uma pessoa assume.
- [`app/agent.py`](app/agent.py): um turno da conversa, da checagem de entrada ao ciclo de ferramentas e à checagem de saída.
- [`app/webhook.py`](app/webhook.py): a porta de entrada, com conferência da assinatura, kill switch, trava de elegibilidade e gravação.
- [`evals/scenarios.yaml`](evals/scenarios.yaml): as conversas que definem o comportamento esperado.
- [`docs/adr/`](docs/adr/): as decisões, com as opções consideradas e as consequências.

## Como foi feito

O código foi escrito com o [Claude Code](https://claude.com/claude-code). A descoberta com a corretora, as regras de negócio, as decisões e os testes de campo foram conduzidos por mim.

## O problema

Os leads chegam pelo WhatsApp a partir de anúncios da Meta. A corretora responde a todos sozinha e gasta de **3 a 6 horas por dia** no primeiro contato. Durante os plantões de vendas, a primeira resposta leva cerca de uma hora ou mais, e resposta lenta perde lead.

## O que a descoberta mudou

O primeiro pedido foi "um agente que vende apartamentos". Doze conversas reais de venda mostraram outra coisa: a corretora vende **crédito habitacional** (financiamento do Minha Casa Minha Vida pela Caixa), não apartamentos. Um lead vira venda depois de uma análise de crédito e de uma visita ao plantão, nunca por escolher uma unidade no chat.

Por isso, o trabalho do agente é mais restrito e mais seguro:

- qualificar o lead e levá-lo a uma **análise de crédito** ou a uma **visita ao plantão**;
- nunca informar preço, desconto ou valor de parcela, nunca prometer crédito e nunca enviar plantas; quando o cliente pergunta o preço, explicar que depende da análise de crédito e convidá-lo para fazê-la;
- nunca descartar um lead, mesmo que a renda dele não se encaixe hoje;
- tratar "agora não é um bom momento" como motivo para convidar para uma visita, não para desistir;
- falar como a corretora: mensagens curtas e acolhedoras, apresentando-se como assistente virtual dela e sempre oferecendo a opção de falar diretamente com ela.

## Escopo do v1

| Dentro do escopo | Fora do escopo |
| --- | --- |
| Saudação e qualificação | Preço, desconto, entrada ou parcela com número |
| Perguntas sobre preço, respondidas com o passo 1: o valor depende da análise de crédito | Promessas ou estimativas de crédito, prazos de entrega |
| Regiões com empreendimentos disponíveis (das planilhas da corretora) | Plantas e metragens |
| Lista de documentos por tipo de renda, incluindo certidão de casamento ou de divórcio para todo comprador, e composição de renda com qualquer pessoa | Integração com o CRM (Leadfy), prevista para depois |
| Horários de visita nos plantões de vendas, com os endereços; a corretora confirma a visita | Pós-venda (feito pela construtora) |
| Passagem para a corretora | Leads de fora do WhatsApp; conversas pessoais, clientes antigos e negociações em andamento no número principal |

Horário de atendimento: das 6h às 21h (São Paulo). Fora dele, o agente só envia uma mensagem de boas-vindas. De manhã, o primeiro evento do webhook a partir das 6h faz com que ele responda a quem escreveu à noite, uma vez por dia ([ADR 0007](docs/adr/0007-kill-switch-by-whatsapp-command.md)).

## Guardrails e participação humana

| Gatilho | O que o cliente recebe | O que a corretora recebe |
| --- | --- | --- |
| O cliente menciona restrição no nome (SPC, Serasa, dívidas, problema no CPF, score baixo); negar a restrição ("não tenho restrição") não conta | Uma mensagem-ponte: a corretora cuida disso pessoalmente | Um alerta, na hora |
| O cliente é autônomo, tem renda informal (motorista de aplicativo, bicos, faxina, freelancer, negócio próprio sem MEI) ou comprova a renda pelo imposto de renda | O roteiro normal, sem perguntar de novo como ele trabalha. Quando ele escolhe a análise de crédito on-line ou pede os documentos, o agente envia a lista: documento de identidade, três últimos extratos bancários, comprovante de endereço, e-mail e, se for casado ou divorciado, a certidão. O agente nunca pede a declaração de imposto de renda nem fala dela | Nada ainda: o alerta sai quando os documentos chegam |
| O cliente é MEI (microempreendedor individual) ou tem CNPJ; negar ("não sou MEI") não conta | Uma mensagem-ponte: cada caso é diferente, então a própria corretora analisa | Um alerta com o motivo "MEI", na hora |
| Caso especial: aposentado, pensionista, servidor público ou quem já tem imóvel | Uma mensagem-ponte: cada caso é diferente, então a própria corretora analisa | Um alerta, na hora |
| O cliente pede para falar com a corretora ou com uma pessoa | Uma mensagem-ponte: a corretora continua a conversa | Um alerta, na hora |
| O cliente envia documentos | Uma mensagem-ponte: recebidos e repassados à corretora | Um alerta, na hora |
| O cliente escolhe um horário e um plantão para a visita (o LLM chama `passar_para_corretora`) | Uma mensagem-ponte com o dia, o horário e o plantão, avisando que a corretora confirma | Um alerta com o dia, o horário e o plantão |
| O cliente pergunta o preço pela terceira vez (ou pela segunda, recusando tanto a análise quanto a visita), se irrita, ou nenhum horário ou plantão serve (o LLM chama `passar_para_corretora`) | Uma mensagem-ponte para aquele motivo | Um alerta, na hora, com o horário ou a região de preferência se nenhum servir |
| O cliente pergunta sobre preço, entrada ou parcelas (passo 1) | O agente responde: o valor depende do que a Caixa aprovar para o perfil dele, então o primeiro passo é uma análise de crédito ou uma visita | Nada: o passo 1 é trabalho do agente, não uma passagem |
| O LLM escreve um rascunho que quebra uma trava: preço final, desconto ou condição de pagamento com número; promessa de aprovação de crédito ou do que a Caixa libera; prazo de entrega da obra; qualquer coisa que crie expectativa contratual, como oferecer a tabela de preços | O rascunho nunca é enviado; vai a mensagem-ponte no lugar | Um alerta, na hora |
| A IA devolve texto quebrado (mensagem sem letra nem número, ou com mais pontuação do que eles) | O texto nunca é enviado. A IA é chamada mais uma vez; se quebrar de novo, vai a mensagem-ponte | Um alerta, se quebrar duas vezes |

Só as travas das diretrizes de comportamento da corretora (documento 04) bloqueiam uma resposta. Palavras como "valor", "preço" ou "parcela" nunca bloqueiam sozinhas: o agente precisa delas no passo 1 ([ADR 0003](docs/adr/0003-agent-boundary-no-prices-or-credit.md)).

Em uma passagem, o cliente não fica no silêncio nem recebe uma recusa. As mensagens-ponte são textos fixos no tom da corretora, não gerados pelo LLM: um bloco por motivo em [`app/prompts/pontes.md`](app/prompts/pontes.md), conferido contra as travas na subida do servidor. Primeiro a conversa é passada (com o motivo salvo em `conversas.motivo_passagem`), depois sai a ponte e, por fim, o alerta. Depois da passagem, o agente pausa aquela conversa e, assim, nunca fala por cima da corretora ([ADR 0005](docs/adr/0005-hand-off-with-bridge-message.md)).

Essas regras ficam em [`app/guardrails.py`](app/guardrails.py) e rodam **fora do LLM**, então não dependem de o modelo seguir o prompt. O LLM decide como falar; os guardrails decidem o que nunca pode ser dito e quando uma pessoa assume. Se mesmo assim um preço chegar a um cliente, o agente é desligado com `PARAR AGENTE`: essa é a regra de parada do piloto.

## Arquitetura

Tudo abaixo está construído, menos a conexão com o número principal da corretora, prevista para janeiro de 2027:

```mermaid
flowchart LR
    Lead([Lead no WhatsApp]) --> WA[Número principal da corretora<br/>WhatsApp Coexistence]
    WA -->|webhook| API[FastAPI no Render]
    API -->|PARAR / LIGAR / STATUS AGENTE| KS[(Kill switch<br/>controle_agente)]
    API --> EL{Trava de<br/>elegibilidade}
    EL -->|não elegível| Drop[Ignorado:<br/>nada é salvo]
    EL -->|elegível| IN{Guardrail<br/>de entrada}
    IN -->|passagem| Alert([Mensagem-ponte para o lead,<br/>alerta para a corretora])
    IN -->|primeiro contato| Opening[Abertura fixa<br/>do roteiro da corretora]
    Opening --> WA
    IN -->|continua| LLM[LLM com tool calling<br/>provedor compatível com a OpenAI]
    LLM -->|consultar_regioes<br/>consultar_documentos<br/>consultar_horarios_plantao| Sheets[(Planilhas da corretora:<br/>regiões, agenda dos plantões,<br/>documentos por renda)]
    LLM -->|passar_para_corretora| Alert
    LLM -->|explicar_programa| Explanation[Explicação fixa<br/>do programa]
    Explanation --> WA
    LLM -->|registrar_lead| DB
    LLM --> OUT{Guardrail<br/>de saída}
    OUT -->|liberado| WA
    OUT -->|bloqueado| Alert
    API <--> DB[(PostgreSQL no Neon<br/>estado da conversa)]
```

- **Canal:** API Cloud do WhatsApp por um BSP (YCloud), projetado para usar Coexistence no **número principal** da corretora, para que ela continue respondendo pelo aplicativo WhatsApp Business e pelo WhatsApp Web ([ADR 0006](docs/adr/0006-main-number-via-coexistence.md)).
- **Trava de elegibilidade:** o número principal também recebe conversas pessoais, de clientes antigos e de negociações em andamento. Antes de qualquer gravação, [`app/elegibilidade.py`](app/elegibilidade.py) decide se o agente pode tocar em uma mensagem. No modo `teste`, só passam os números de `NUMEROS_LIBERADOS`; nos modos `observacao` e `producao`, passam também os leads de anúncios de clique para o WhatsApp e os números que já têm uma conversa. Todo o resto recebe um 200, não é salvo e deixa no log só o tipo do evento e o número mascarado. As respostas da própria corretora pelo aplicativo (ecos) só atualizam conversas que já existem, e eventos de histórico e de sincronização de contatos são ignorados.
- **Kill switch:** a corretora (`ALERTA_NUMERO`) ou quem testa (`NUMEROS_LIBERADOS`) envia `PARAR AGENTE`, `LIGAR AGENTE` ou `STATUS AGENTE` pelo WhatsApp, em qualquer modo e a qualquer hora. O estado fica na tabela `controle_agente`, não em uma variável do Render, então vale já no próximo balão, sem novo deploy. Com o agente desligado, as mensagens dos leads continuam sendo salvas e nada é enviado; ao ligar, ele lista as conversas que ninguém respondeu, com um link `wa.me` para cada uma, e retoma as que estão dentro da janela de 24 h do WhatsApp, com um pedido de desculpas antes para quem não teve resposta nenhuma; `STATUS AGENTE` mostra a mesma lista ([ADR 0007](docs/adr/0007-kill-switch-by-whatsapp-command.md)).
- **Respostas interrompidas:** toda resposta é gravada inteira antes de a primeira mensagem sair. Se um deploy ou uma queda parar o processo no meio, uma tarefa que confere a cada 30 s, por alguns minutos depois da subida e de cada evento, envia só as mensagens que faltam e, na passagem, o alerta que não saiu. Uma mensagem do lead que nenhum processo chegou a responder é atendida de novo, uma vez. Uma mensagem pode se repetir se o processo morrer entre enviar e gravar ([ADR 0009](docs/adr/0009-resume-interrupted-replies.md)).
- **Roteiro da corretora:** a abertura e a explicação do programa habitacional são textos fixos em [`app/prompts/roteiro.md`](app/prompts/roteiro.md), enviados pelo código e nunca reescritos pelo modelo. A abertura sai no primeiro contato, sem chamar o modelo; a explicação sai quando o modelo chama `explicar_programa`.
- **Ficha do lead:** a ferramenta `registrar_lead` anota o que o lead conta ao longo da conversa: estágio, se a renda é composta, tipo de trabalho, renda bruta, onde mora, onde quer morar e se já houve contato anterior. Listas fechadas, renda numérica e com limites, e nenhum campo para números de documentos. A ferramenta só valida; o código salva os campos enviados e nada mais, e uma falha no banco nunca segura a resposta. O status do lead (`ativo`, `escalado`, `nutricao`) é definido pelo código na passagem, nunca pelo modelo. Uma rodada só com essa ferramenta não gasta as duas rodadas de ferramentas, uma vez por turno.
- **Métricas:** uma linha por turno no log e na tabela `turnos`: modelo, chamadas ao modelo, tokens de entrada e de saída somados no turno, latência do modelo, ferramentas e resultado (`respondeu`, `passou`, `limite_do_provedor`, `erro`, ou `descartado` quando a resposta foi paga, mas não enviada). Sem texto de mensagem e com o número mascarado no log. A view `metricas_conversas` soma tudo por conversa, com custo estimado, latência média, motivo da passagem e tempo até a primeira resposta, contado só das 6h às 21h. Uma falha aqui nunca segura a resposta.
- **Alertas:** toda passagem envia à corretora o nome e o número do lead, o motivo, se já houve contato anterior e, no caso de visita, o dia, o horário e o plantão ([`app/alerta.py`](app/alerta.py)). `ALERTA_NUMERO` recebe os alertas e `ALERTA_REMETENTE` os envia (padrão `WHATSAPP_NUMERO_EMPRESA`). No modo `producao`, `ALERTA_NUMERO` é obrigatório: ausente ou vazio, o servidor não sobe; em `teste` e `observacao`, é opcional e o log da subida avisa. O alerta usa um modelo de mensagem do WhatsApp (`alerta_passagem`), que chega também fora da janela de 24 horas; se o modelo for recusado, o alerta vai como texto livre, que só chega se o número de destino tiver escrito para o remetente nas últimas 24 horas.
- **Serviço:** Python e FastAPI, publicado no Render.
- **Modelo:** LLM com tool calling por qualquer provedor com uma API de Chat Completions compatível com a OpenAI, definido por variáveis de ambiente.
- **Fonte da verdade:** as planilhas da própria corretora no Google Drive. Ela nunca precisa aprender uma ferramenta nova. Com `PLANILHAS_ATIVAS=true`, o agente lê delas as regiões, os documentos, a agenda dos plantões e os endereços, por uma conta de serviço só de leitura, com cache de 10 minutos; se o Google falhar ou uma planilha vier inválida, ele mantém a última versão boa ou os CSVs de `app/dados/` ([ADR 0008](docs/adr/0008-google-sheets-as-data-source.md)).

## Métricas de sucesso

| Métrica | Ponto de partida | Meta |
| --- | --- | --- |
| Tempo até a primeira resposta (6h às 21h) | ~1 h, mais durante os plantões | 5 min ou menos |
| Leads que enviam documentos ou marcam visita | 3 a 4 em cada 10 | pelo menos 30% no primeiro mês |
| Horas da corretora no primeiro contato | 3 a 6 h/dia | metade |
| Vendas que vieram pelo agente | não acompanhadas | relatadas todo mês |

Os pontos de partida são estimativas da própria corretora, feitas antes do piloto.

## Principais decisões

| Nº | Decisão |
| --- | --- |
| [0001](docs/adr/0001-coexistence-on-dedicated-number.md) | ~~Número dedicado com Coexistence do WhatsApp pela YCloud~~ (substituída pela 0006) |
| [0002](docs/adr/0002-render-free-tier-for-the-pilot.md) | Plano grátis do Render no piloto |
| [0003](docs/adr/0003-agent-boundary-no-prices-or-credit.md) | O agente nunca informa preços nem promete crédito |
| [0004](docs/adr/0004-never-discard-a-lead.md) | O agente nunca descarta um lead |
| [0005](docs/adr/0005-hand-off-with-bridge-message.md) | Passagem: alertar a corretora e enviar uma mensagem-ponte, nunca silêncio |
| [0006](docs/adr/0006-main-number-via-coexistence.md) | Número principal com Coexistence, atrás de uma trava de elegibilidade; o chip novo recebe os alertas |
| [0007](docs/adr/0007-kill-switch-by-whatsapp-command.md) | Kill switch por comando no WhatsApp, guardado no banco |
| [0008](docs/adr/0008-google-sheets-as-data-source.md) | As planilhas do Google da corretora como fonte de dados, com cache e os CSVs como reserva |
| [0009](docs/adr/0009-resume-interrupted-replies.md) | As respostas são gravadas antes do envio, e outro processo as retoma |

## Qualidade: testes e evals

- **Testes dos guardrails** ([`tests/test_guardrails.py`](tests/test_guardrails.py)): a regra de parada, os gatilhos de passagem e o horário de atendimento, incluindo casos que *não* podem disparar (perguntar quais documentos são necessários não é o mesmo que enviá-los).
- **Testes do webhook** ([`tests/test_webhook.py`](tests/test_webhook.py)): a conferência da assinatura da YCloud (válida, segredo errado, corpo alterado, timestamp vencido, cabeçalho malformado) e a rota `/webhook/ycloud`.
- **Testes de elegibilidade** ([`tests/test_elegibilidade.py`](tests/test_elegibilidade.py), além de testes da rota no arquivo do webhook): o modo de teste bloqueia números fora da lista, o de produção aceita leads de anúncio e recusa números sem anúncio e sem conversa, um eco nunca cria um lead, eventos de histórico são ignorados e o log nunca guarda texto de mensagem nem número completo.
- **Testes de privacidade** ([`tests/test_privacidade.py`](tests/test_privacidade.py), além de casos nos arquivos de eventos, agente, webhook e banco): os três formatos de CPF são removidos, um telefone com DDD permanece, e o CPF não chega ao banco, ao modelo nem ao log.
- **Testes de banco** ([`tests/test_repositorio.py`](tests/test_repositorio.py)): as mesmas regras em um PostgreSQL de verdade: eventos duplicados, a resposta da corretora pausando o agente e nada salvo para uma mensagem não elegível.
- **Evals por cenário** ([`evals/scenarios.yaml`](evals/scenarios.yaml)): conversas escritas primeiro a partir da especificação, antes da lógica do agente, e ampliadas com os testes de campo. Toda execução confere se os cenários batem com os guardrails; a abertura, o pedido direto de visita e as passagens que não precisam do modelo também rodam no CI. Com `LLM_API_KEY` definida, o mesmo arquivo confere a última resposta do agente real.
- **Testes das planilhas** ([`tests/test_planilhas.py`](tests/test_planilhas.py)): sem rede. Planilha válida, coluna a mais, coluna faltando, valor fora de uma lista, plantão sem endereço, Google fora do ar com e sem cache, o cache de 10 minutos e a subida com `PLANILHAS_ATIVAS` desligada e com chave inválida.
- **Testes do agente e do atendimento** ([`tests/test_agent.py`](tests/test_agent.py), [`tests/test_atendimento.py`](tests/test_atendimento.py), [`tests/test_controle.py`](tests/test_controle.py), [`tests/test_retomada.py`](tests/test_retomada.py), [`tests/test_metricas.py`](tests/test_metricas.py)): o ciclo de ferramentas com um modelo falso, as passagens, o kill switch, a retomada da manhã, as respostas cortadas por um processo que morreu e as métricas.
- **CI:** todo push na `main` e todo pull request rodam a suíte no GitHub Actions, com um serviço PostgreSQL para os testes de banco. Os evals que chamam o modelo real são pulados ali, porque o CI não tem chave de API.

## Rodar localmente

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
fastapi dev app/main.py   # http://127.0.0.1:8000/health
pytest -v

# testes de banco (pulados sem DATABASE_URL_TEST)
docker compose up -d
DATABASE_URL_TEST=postgresql://postgres:postgres@localhost:5433/agente_teste pytest -v
```

O servidor precisa de `YCLOUD_WEBHOOK_SECRET`, `DATABASE_URL`, `LLM_BASE_URL` (a URL base compatível com a OpenAI, `https://`), `LLM_API_KEY`, `LLM_MODEL`, `YCLOUD_API_KEY` e `WHATSAPP_NUMERO_EMPRESA` (o número principal, em E.164). `AGENTE_MODO` e `NUMEROS_LIBERADOS` (números em E.164 separados por vírgula, como `+5511999998888`) controlam quem é salvo e quem recebe resposta:

| `AGENTE_MODO` | Salva | Recebe resposta |
| --- | --- | --- |
| `teste` (padrão) | números da lista | números da lista |
| `observacao` | números da lista, leads de anúncio, conversas existentes | números da lista |
| `producao` | números da lista, leads de anúncio, conversas existentes | todos os que foram salvos |

`ALERTA_NUMERO` e `ALERTA_REMETENTE` (E.164) definem o alerta de passagem. `ALERTA_NUMERO` é obrigatório em `producao` e opcional nos outros modos; sem ele, ou com os dois iguais, nenhum alerta é enviado e o log avisa. `LLM_MAX_HISTORY_MESSAGES` (padrão 30) limita quantas mensagens anteriores vão para o modelo; o prompt de sistema vai sempre. `LLM_REASONING_EFFORT` (opcional, como `medium`) é enviado como `reasoning_effort` para modelos que raciocinam antes de responder; o raciocínio conta no limite de 500 tokens de saída. `LLM_PRICE_INPUT_PER_MILLION` e `LLM_PRICE_OUTPUT_PER_MILLION` (opcionais, as duas ou nenhuma) dão preço aos tokens para o custo estimado; sem elas, o custo fica vazio. `PLANILHAS_ATIVAS` (padrão `false`) troca a fonte de dados para as planilhas da corretora; com `true`, `GOOGLE_SERVICE_ACCOUNT_JSON` (a chave JSON inteira da conta de serviço) é obrigatória, e `PLANILHA_REGIOES_ID`, `PLANILHA_PLANTAO_ID` e `PLANILHA_DOCUMENTOS_ID` substituem os IDs padrão das planilhas. `python scripts/comparar_planilhas.py` mostra o que difere entre as planilhas e os CSVs antes de ligar. Veja o `.env.example`. Um valor ausente ou inválido impede o servidor de subir. Os evals do agente em `tests/test_evals.py` chamam o modelo real e só rodam com `LLM_API_KEY` definida. `scripts/smoke_llm.py` confere o provedor e o tool calling sem tocar no banco nem no WhatsApp. Crie as tabelas com `python scripts/criar_tabelas.py`.

## Próximos passos

- [x] Descoberta: 12 conversas reais analisadas, especificação do v1 escrita (15 seções)
- [x] Aplicativo da Meta criado e mensagem de teste enviada pela API Cloud
- [x] Serviço FastAPI publicado no Render
- [x] Guardrails determinísticos e evals por cenário no CI
- [x] Webhook da YCloud com conferência de assinatura HMAC
- [x] Entrada de mensagens: mensagens dos leads e as da corretora pelo aplicativo salvas no PostgreSQL; a resposta da corretora pausa o agente
- [x] Trava de elegibilidade para o número principal da corretora (modos de teste, observação e produção)
- [x] Tratamento das mensagens: guardrail de entrada, LLM, guardrail de saída, resposta
- [x] LLM com tool calling para regiões, documentos e horários dos plantões
- [x] Passagem com mensagens-ponte fixas e alerta para a corretora
- [x] Horários de visita oferecidos no chat; a escolha vai para a corretora, que confirma
- [x] Kill switch por comando no WhatsApp e retomada das conversas em espera
- [x] Respostas interrompidas retomadas por outro processo
- [x] Ficha do lead preenchida pelo modelo (`registrar_lead`) e métricas por turno e por conversa (`turnos`, `metricas_conversas`)
- [x] Planilhas do Google da corretora como fonte de dados opcional, com os CSVs como reserva
- [x] Roteiro da corretora: abertura e explicação do programa fixas
- [x] Testes de campo no WhatsApp com números liberados
- [ ] Conectar o número principal da corretora com Coexistence (previsto para janeiro de 2027)
- [ ] Piloto com leads reais (previsto para janeiro de 2027)
- [ ] Relatório mensal de métricas para a corretora

Plano de implantação ([ADR 0006](docs/adr/0006-main-number-via-coexistence.md)):

1. **Conectar** o número principal à YCloud com Coexistence, com o serviço em `AGENTE_MODO=teste` e só os números da própria equipe em `NUMEROS_LIBERADOS`. Não compartilhar o histórico de conversas. A conexão desconecta os aparelhos vinculados: vincule o WhatsApp Web de novo (o aplicativo do WhatsApp para Windows não é compatível) e saiba que as listas de transmissão passam a ser só de leitura.
2. **Testar** a partir dos números da lista. Todas as outras conversas aparecem nos logs do Render só como `Evento não elegível`, com o número mascarado, e nada delas chega ao banco.
3. **Entrar em produção** com `AGENTE_MODO=producao`: o agente atende os leads de anúncios de clique para o WhatsApp e as conversas que já tem. Conversas pessoais, clientes antigos e negociações em andamento ficam com a corretora.
4. **Desligar** a qualquer momento enviando `PARAR AGENTE`: as mensagens dos leads continuam sendo salvas, mas nada é enviado. Para o serviço ignorar também todas as mensagens de leads, use `AGENTE_MODO=teste` com `NUMEROS_LIBERADOS` vazio; o número continua conectado.

## Privacidade

Não há dados reais de clientes neste repositório; todas as conversas dos testes e dos evals são sintéticas. No número principal da corretora, uma mensagem de quem não é um número da lista, um lead de anúncio ou uma conversa existente nunca é guardada: a trava de elegibilidade a descarta antes do banco, e o log mantém só o número mascarado. Os documentos que os leads enviam (identidade, holerites, extratos bancários) nunca são baixados: o serviço guarda só o tipo da mensagem e a legenda, e o arquivo fica no WhatsApp para a corretora. Um CPF digitado em uma mensagem ou legenda é trocado por `[CPF removido]` antes de a mensagem ser salva e antes de a conversa ir para o modelo ([`app/privacidade.py`](app/privacidade.py)): a análise de crédito é da corretora, então o agente nunca precisa dele. Onze dígitos seguidos só contam como CPF quando os dígitos verificadores batem, então os telefones permanecem. O nome do negócio aparece com a permissão da corretora.
