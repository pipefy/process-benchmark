# Expense reimbursement

Build a Pipefy process that pays back work expenses.

- Use these phases, in this order: Manager approval, Finance review, Payment, Paid, Rejected. Paid and Rejected are final phases.
- The start form asks for the expense, the amount, the date, the receipt as an attachment and the payment details. All are required.
- A new request starts in Manager approval. The manager chooses Approved or Rejected. An approved request goes to Finance review by itself.
- In Finance review, Finance chooses Approved or Rejected. An approved request goes to Payment by itself.
- In both reviews, a rejection needs a written reason. While the reason is empty, the card stays in the phase. With the decision and the reason filled, in any order, the card goes to Rejected by itself.
- In Payment, Finance fills in the payment date. Then the card goes to Paid, by hand or by itself.
- Do not use AI agents, integrations or e-mails.
