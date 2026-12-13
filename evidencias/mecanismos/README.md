# Evidências por mecanismo

Os arquivos JSONL preservam as linhas originais dos logs. Cada trecho pode ser localizado por `cid` nos [logs da BASELINE](../baseline/compras.logs.txt) ou nos [logs da FAULT-TOLERANT](../fault-tolerant/compras.logs.txt). Os horários estão em UTC. As latências da tabela principal vêm do cliente. O campo `ms` nos logs mede o tempo observado pelo serviço que escreveu o evento.

## Prazo da compra · P1

Na `BASELINE`, o pedido `parte3-45d633090fd3-0002` esperou 2.007 ms pelo voo e 4.004 ms pela venda antes de voltar com erro. Na `FAULT-TOLERANT`, o pedido `parte3-7c136ad8b488-0007` esperou 2.005 ms pelo voo, saiu da chamada de venda após 2.501 ms e retornou `200` em 4.513 ms no log. No cliente, esse foi o caso mais lento da versão tolerante, com 4.521,601 ms. Nesta rodada, os limites por etapa atuaram e todas as compras ficaram abaixo de 5 s. O teste de prazo da Parte 2 registra o cenário de expiração total com o Exchange pausado. [Trecho do log](prazo.jsonl) · [Prazo global](../../imdtravel/main.py#L199) · [Limite da venda](../../imdtravel/main.py#L573) · [Teste complementar](../../tests/parte2/prazo.txt)

## Validação e cache de câmbio · P2 e P6

No pedido `parte3-7c136ad8b488-0004`, o IMDTravel rejeitou a taxa `5.4961E+8` e usou `5,4961` do cache, com idade de 0,121 s e limite de 60 s. A venda foi gravada e a compra voltou com `201` e `exchange-rate-cached`. Na `BASELINE`, o pedido `parte3-45d633090fd3-0003` mostra uma taxa `NaN` que só foi rejeitada depois da venda e do crédito do bônus. [Trecho do log](cambio.jsonl) · [Validação da taxa](../../imdtravel/exchange.py#L74) · [Uso do cache](../../imdtravel/main.py#L451)

## Cache de voo · P6

No pedido `parte3-7c136ad8b488-0022`, o AirlinesHub aplicou 2.000 ms de atraso. O IMDTravel interrompeu a consulta após 1.502 ms e usou o preço em cache de `IMD100` para `2026-12-01`. O preço tinha 8,887 s e o limite era de 300 s. A compra avançou até o câmbio e terminou com `500 sell-unavailable` porque o disjuntor de venda estava aberto. O teste isolado da Parte 2 documenta dois `201` com `flight-price-cached`. [Trecho do log](cache-voo.jsonl) · [Espera e fallback do voo](../../imdtravel/main.py#L308) · [Cache por voo e data](../../imdtravel/flight.py#L92) · [Teste complementar](../../tests/parte2/voo.txt#L6)

## Omissão na venda · P3 e P4

Para `parte3-7c136ad8b488-0008`, o AirlinesHub registrou um único `POST /sell` e omitiu a confirmação `201`. O IMDTravel registrou `airlineshub.sell.omission` e devolveu `200` com `status: unknown` e `sell-confirmation-unknown`. O ID ficou fora de `/sales` e de `/points`. [Trecho do log](omissao.jsonl) · [Tratamento da venda](../../imdtravel/main.py#L551) · [Respostas da carga](../fault-tolerant/compras.jsonl)

## Bônus pendente e entrega pelo worker · P5

No pedido `parte3-7c136ad8b488-0003`, a venda foi gravada antes de o Fidelity cair. O cliente recebeu `201` com `bonus-pending`. O worker consultou `/points` em ciclos diferentes antes de uma nova tentativa. Às 21:51:09, o Fidelity confirmou o crédito e o worker registrou `bonus.delivered`. O estado final contém um crédito para esse ID e um por cada uma das seis vendas confirmadas. O trecho mostra a consulta de reconciliação e o reenvio bem-sucedido. A recuperação de um crédito já aplicado com a resposta perdida está no teste unitário. [Trecho do log](bonus.jsonl) · [Gravação atômica](../../imdtravel/sales.py#L75) · [Envio e reconciliação](../../imdtravel/bonus.py#L75) · [Estado final](../fault-tolerant/compras.estado.json) · [Teste complementar](../../tests/parte2/test_bonus_unit.py)

## Disjuntores · P7

O disjuntor de `/sell` abriu após a falha de `parte3-7c136ad8b488-0007` e recusou a chamada de `parte3-7c136ad8b488-0011`. Os logs registraram 110 recusas dessa operação. O ciclo completo de recuperação aparece no disjuntor do Fidelity para `parte3-7c136ad8b488-0003`. Ele abriu às 21:51:01,423, recusou uma tentativa enquanto aberto, passou para `half_open` às 21:51:07,426 e fechou após a consulta de verificação. [Trecho do log](disjuntores.jsonl) · [Decisão do disjuntor](../../imdtravel/circuit.py#L71)
