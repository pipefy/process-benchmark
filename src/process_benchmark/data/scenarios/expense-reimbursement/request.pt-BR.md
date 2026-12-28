# Reembolso de despesas

Monte um processo no Pipefy que reembolsa despesas de trabalho.

- Use estas fases, nesta ordem: Aprovação do gestor, Conferência do financeiro, Pagamento, Pago, Reprovado. Pago e Reprovado são fases finais.
- O formulário inicial pede a despesa, o valor, a data, o comprovante em anexo e os dados de pagamento. Todos são obrigatórios.
- Um pedido novo começa em Aprovação do gestor. O gestor escolhe Aprovado ou Reprovado. Um pedido aprovado vai sozinho para Conferência do financeiro.
- Em Conferência do financeiro, o financeiro escolhe Aprovado ou Reprovado. Um pedido aprovado vai sozinho para Pagamento.
- Nas duas análises, a reprovação exige um motivo escrito. Enquanto o motivo estiver vazio, o card fica na fase. Com a decisão e o motivo preenchidos, em qualquer ordem, o card vai sozinho para Reprovado.
- Em Pagamento, o financeiro preenche a data do pagamento. Depois o card vai para Pago, à mão ou sozinho.
- Não use agentes de IA, integrações nem e-mails.
