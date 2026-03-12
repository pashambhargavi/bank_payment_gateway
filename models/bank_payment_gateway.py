import logging
import json

from odoo import models, fields, api, _
from odoo.exceptions import ValidationError

_logger = logging.getLogger(__name__)


class BankPaymentGateway(models.Model):
    _name = 'bank.payment.gateway'
    _description = 'Bank Payment Gateway Log'
    _order = 'create_date desc'
    _rec_name = 'transaction_reference'
    _inherit = ['mail.thread', 'mail.activity.mixin']

    transaction_reference = fields.Char(
        string='Transaction Reference',
        required=True,
        index=True,
        copy=False,
        tracking=True,
    )
    invoice_id = fields.Many2one(
        comodel_name='account.move',
        string='Invoice',
        domain=[('move_type', 'in', ['out_invoice', 'in_invoice'])],
        ondelete='restrict',
        tracking=True,
    )
    invoice_number = fields.Char(
        string='Invoice Number',
        related='invoice_id.name',
        store=True,
        readonly=True,
    )
    currency_id = fields.Many2one(
        comodel_name='res.currency',
        string='Currency',
        default=lambda self: self.env.company.currency_id,
    )
    amount = fields.Monetary(
        string='Amount',
        currency_field='currency_id',
        required=True,
        tracking=True,
    )
    payment_status = fields.Selection(
        selection=[
            ('pending', 'Pending'),
            ('success', 'Success'),
            ('failed', 'Failed'),
        ],
        string='Payment Status',
        default='pending',
        required=True,
        index=True,
        tracking=True,
    )
    gateway_response = fields.Text(
        string='Gateway Response (JSON)',
        readonly=True,
    )
    journal_entry_id = fields.Many2one(
        comodel_name='account.move',
        string='Linked Journal Entry',
        ondelete='restrict',
        readonly=True,
    )
    payment_id = fields.Many2one(
        comodel_name='account.payment',
        string='Payment Record',
        readonly=True,
    )
    company_id = fields.Many2one(
        comodel_name='res.company',
        string='Company',
        default=lambda self: self.env.company,
        required=True,
    )
    notes = fields.Text(string='Notes / Error Info')

    _sql_constraints = [
        (
            'transaction_reference_uniq',
            'UNIQUE(transaction_reference)',
            'Transaction Reference must be unique!',
        ),
    ]

    @api.constrains('amount')
    def _check_amount(self):
        for record in self:
            if record.amount <= 0:
                raise ValidationError(_('Amount must be greater than zero.'))
