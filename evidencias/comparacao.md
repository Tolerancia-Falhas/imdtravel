# Comparação das execuções oficiais

As tags `BASELINE` (`7e5089e`) e `FAULT-TOLERANT` (`a432763`) receberam os mesmos 120 pedidos, com concorrência 4, espera de 30 s no cliente, mesmo catálogo e o mesmo [perfil de falhas simultâneas](falhas-juntas.json). A comparação usa [uma execução por versão](README.md#execução-oficial). Os sorteios de falha ocorreram independentemente em cada execução.

| Métrica | BASELINE | FAULT-TOLERANT |
|---|---:|---:|
| Compras tentadas | 120 | 120 |
| Respostas `200` | 0 | 4 |
| Compras confirmadas `201` | 5 | 6 |
| Respostas `409` | 0 | 0 |
| Respostas `500` | 115 | 110 |
| Respostas `502` | 0 | 0 |
| Respostas `503` | 0 | 0 |
| Respostas `504` | 0 | 0 |
| Tentativas sem resposta | 0 | 0 |
| Tempo médio no cliente | 3.516,782 ms | 327,430 ms |
| p95 no cliente | 6.031,355 ms | 2.026,532 ms |
| Tempo máximo no cliente | 6.052,348 ms | 4.521,601 ms |
| Compras acima de 5 s | 41 | 0 |
| Assentos consumidos | 114 | 10 |
| Vendas em `/sales` | 5 | 6 |
| Vendas em `/sales` com valor inválido | 0 | 0 |
| Assentos consumidos sem registro em `/sales` | 109 | 4 |
| Confirmações `201` enviadas pelo AirlinesHub | 55 | 6 |
| Bônus devidos por assento consumido | 114 | 10 |
| Bônus creditados em `/points` | 6 | 6 |
| Total de pontos creditados | 3007 | 2596 |

## O que os logs explicam

- **Prazo e falha rápida.** As esperas por voo e venda ficaram limitadas na versão tolerante. Na compra mais lenta dessa versão, a espera pelo voo levou 2.005 ms e a venda foi interrompida após 2.501 ms. O cliente recebeu a resposta em 4.521,601 ms. O disjuntor de venda também recusou 110 chamadas antes de enviar o pedido ao AirlinesHub, o que ajuda a explicar a média de 327,430 ms. [Prazo e disjuntores](mecanismos/README.md)
- **Estoque e confirmação.** O AirlinesHub recebeu 114 chamadas de venda na `BASELINE` e 10 na `FAULT-TOLERANT`. A menor exposição à venda contribuiu para a queda de 109 para 4 assentos sem registro. Os quatro casos restantes na versão tolerante tiveram uma confirmação omitida e retornaram `200 unknown`. O total de compras confirmadas passou de 5 para 6, com 110 respostas `500` na versão tolerante. [Omissão](mecanismos/README.md#omissão-na-venda--p3-e-p4)
- **Valores e caches.** O total de vendas com valor inválido registrado foi zero nas duas versões. Os logs mostram em que ponto a proteção agiu. A `BASELINE` chegou a vender e creditar um bônus antes de rejeitar uma taxa `NaN` na gravação. A versão tolerante rejeitou uma taxa fora da faixa antes da venda, usou uma taxa recente e confirmou a compra. O cache de voo também foi usado na rodada oficial. As compras que o usaram terminaram sem confirmação de venda, e o teste isolado da Parte 2 registra compras concluídas com esse cache. [Câmbio e cache de voo](mecanismos/README.md#validação-e-cache-de-câmbio--p2-e-p6)
- **Bônus.** As duas versões terminaram com seis créditos. Na `FAULT-TOLERANT`, houve um crédito por venda confirmada, incluindo um entregue pelo worker após a última resposta de compra. A base de 10 bônus por assento inclui quatro vendas de resultado incerto. Na `BASELINE`, um dos seis créditos correspondeu a uma venda ausente de `/sales`. [Entrega de bônus](mecanismos/README.md#bônus-pendente-e-entrega-pelo-worker--p5)

A tabela pode ser regenerada com `python evidencias/comparar.py`. O script verifica a sequência de pedidos, os parâmetros comuns e a distribuição dos códigos HTTP antes de imprimir os resultados.
