# Piloto das quatro falhas simultâneas

Executamos as tags `BASELINE` (`7e5089e`) e `FAULT-TOLERANT` (`a432763`) em 07/12/2026, sucessivamente na mesma máquina. Ambas receberam a mesma sequência de **120 compras**, com concorrência **4**, espera de **30 s** no cliente e o mesmo [perfil de falhas](../falhas-juntas.json). Cada uma começou em um projeto Compose novo, com histórico vazio, três voos, sete dias a partir de 01/12/2026 e 20 assentos por par voo e dia.

Máquina com Windows 11 Pro, Intel Core i7-13620H com 16 processadores lógicos e 31,6 GiB de RAM. Docker Engine 29.5.3 em Linux amd64 via Docker Desktop, Compose 5.1.4 e Python 3.14.6.

| Evento observado | BASELINE | FAULT-TOLERANT |
|---|---:|---:|
| Compras com atraso aplicado em `/flight` | 72 | 26 |
| Compras com taxa corrompida em `/convert` | 41 | 26 |
| Compras com resposta omitida em `/sell` | 68 | 12 |
| Compras cujo ID aparece em aplicação do crash em `/bonus` | 7 | 2 |
| Janelas de crash iniciadas no Fidelity | 7 | 3 |

Uma compra pode aparecer em mais de uma linha. As quatro primeiras linhas contam `cid` distintos. A última conta eventos de abertura de janela e inclui quedas disparadas pela entrega de bônus pendentes.

Os resumos [BASELINE](BASELINE.falhas.json) e [FAULT-TOLERANT](FAULT-TOLERANT.falhas.json) guardam a configuração lida dos containers e dois eventos de cada falha, com os IDs de correlação. O [guia de execução](../README.md#piloto-com-as-quatro-falhas) mostra como coletar as compras e os logs completos.

No piloto, a `BASELINE` respondeu 12 vezes com `201` e 108 com `500`. A `FAULT-TOLERANT` respondeu 5 vezes com `201`, 12 com `200` e 103 com `500`. Os logs da versão tolerante registraram 99 recusas pelo disjuntor de `/sell`. Isso mostra que a carga exerceu as quatro falhas e também acionou um mecanismo que reduziu o número de tentativas de venda durante as janelas abertas.
