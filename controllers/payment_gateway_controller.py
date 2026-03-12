import json
import logging

from odoo import http
from odoo.http import request, Response
from odoo.fields import Date

_logger = logging.getLogger(__name__)

SYSTEM_PARAM_TOKEN_KEY = 'bank_payment_gateway.api_token'


def json_response(data, status=200):
    return Response(
        json.dumps(data),
        status=status,
        mimetype='application/json',
    )


def _extract_token(req):
    token = req.headers.get('x-api-key', '').strip()
    if token:
        return token
    auth = req.headers.get('Authorization', '').strip()
    if auth.startswith('Bearer '):
        return auth[len('Bearer '):].strip()
    return auth


class PaymentGatewayController(http.Controller):

    @http.route(
        '/gateway/payment/confirm',
        type='http',
        auth='none',
        methods=['POST'],
        csrf=False,
    )
    def confirm_payment(self, **kwargs):
        # STEP 1: Parse JSON body
        try:
            body = request.httprequest.get_data(as_text=True)
            payload = json.loads(body) if body else {}
        except Exception as exc:
            _logger.warning('PaymentGateway | Invalid JSON body: %s', exc)
            return json_response({'success': False, 'error': 'Invalid JSON payload.'}, 400)

        _logger.info('PaymentGateway | Payload received: %s', json.dumps(payload))

        # STEP 2: Build sudo environment
        try:
            sudo_env = request.env(user=request.env.ref('base.user_admin').id)
        except Exception as exc:
            _logger.error('PaymentGateway | Cannot build env: %s', exc)
            return json_response({'success': False, 'error': 'Server configuration error.'}, 500)

        # STEP 3: Load expected token from System Parameters
        expected_token = sudo_env['ir.config_parameter'].sudo().get_param(
            SYSTEM_PARAM_TOKEN_KEY, ''
        ).strip()

        if not expected_token:
            msg = (
                'System parameter "bank_payment_gateway.api_token" is not set in Odoo. '
                'Go to Settings > Technical > System Parameters and create it.'
            )
            _logger.error('PaymentGateway | %s', msg)
            return json_response({'success': False, 'error': msg}, 500)

        # STEP 4: Validate token
        provided_token = _extract_token(request.httprequest)
        if not provided_token or provided_token != expected_token:
            _logger.warning('PaymentGateway | Unauthorized request.')
            return json_response({'success': False, 'error': 'Unauthorized. Invalid or missing token.'}, 401)

        # STEP 5: Validate required fields
        required = ['transaction_ref', 'invoice_number', 'amount', 'status']
        missing = [f for f in required if not str(payload.get(f, '')).strip()]
        if missing:
            return json_response(
                {'success': False, 'error': f'Missing required fields: {", ".join(missing)}'},
                400,
            )

        transaction_ref = str(payload['transaction_ref']).strip()
        invoice_number  = str(payload['invoice_number']).strip()
        status          = str(payload['status']).strip().lower()
        currency_code   = str(payload.get('currency', '')).strip().upper()

        try:
            amount = float(payload['amount'])
        except (ValueError, TypeError):
            return json_response({'success': False, 'error': 'amount must be a number.'}, 400)

        if amount <= 0:
            return json_response({'success': False, 'error': 'amount must be greater than zero.'}, 400)

        if status not in ('success', 'failed'):
            return json_response({'success': False, 'error': 'status must be "success" or "failed".'}, 400)

        # STEP 6: Idempotency check
        GatewayModel = sudo_env['bank.payment.gateway'].sudo()
        existing = GatewayModel.search([('transaction_reference', '=', transaction_ref)], limit=1)
        if existing:
            _logger.info('PaymentGateway | Duplicate txn %s – skipping.', transaction_ref)
            return json_response({
                'success': True,
                'message': 'Transaction already processed (duplicate ignored).',
                'transaction_ref': transaction_ref,
                'payment_status': existing.payment_status,
                'gateway_record_id': existing.id,
            })

        # STEP 7: Find the invoice
        invoice = sudo_env['account.move'].sudo().search([
            ('name', '=', invoice_number),
            ('move_type', 'in', ['out_invoice', 'in_invoice']),
            ('state', '=', 'posted'),
        ], limit=1)

        if not invoice:
            _logger.warning('PaymentGateway | Invoice "%s" not found.', invoice_number)
            GatewayModel.create({
                'transaction_reference': transaction_ref,
                'amount': amount,
                'payment_status': 'failed',
                'gateway_response': json.dumps(payload, indent=2),
                'notes': f'Invoice "{invoice_number}" not found or not in posted state.',
            })
            return json_response({
                'success': False,
                'error': f'Invoice "{invoice_number}" not found or not posted.',
                'hint': 'Make sure invoice is confirmed (Posted) and name matches exactly.',
            }, 404)

        # STEP 8: Resolve currency
        currency = None
        if currency_code:
            currency = sudo_env['res.currency'].sudo().search([('name', '=', currency_code)], limit=1)
        if not currency:
            currency = sudo_env.company.currency_id

        # STEP 9: Base gateway record values
        gateway_vals = {
            'transaction_reference': transaction_ref,
            'invoice_id': invoice.id,
            'amount': amount,
            'currency_id': currency.id,
            'payment_status': status,
            'gateway_response': json.dumps(payload, indent=2),
        }

        # STEP 10: Handle failed status
        if status == 'failed':
            try:
                record = GatewayModel.create(gateway_vals)
                return json_response({
                    'success': True,
                    'message': 'Failed payment recorded. No payment entry created.',
                    'transaction_ref': transaction_ref,
                    'gateway_record_id': record.id,
                })
            except Exception as exc:
                _logger.exception('PaymentGateway | Error saving failed record: %s', exc)
                return json_response({'success': False, 'error': str(exc)}, 500)

        # STEP 11: Handle success status — create payment + reconcile
        try:
            bank_journal = sudo_env['account.journal'].sudo().search([
                ('type', '=', 'bank'),
                ('company_id', '=', sudo_env.company.id),
            ], limit=1)

            if not bank_journal:
                gateway_vals.update({'payment_status': 'failed', 'notes': 'No Bank journal found in Odoo.'})
                GatewayModel.create(gateway_vals)
                return json_response({
                    'success': False,
                    'error': 'No Bank journal found. Add one under Accounting > Configuration > Journals.',
                }, 500)

            payment_type = 'inbound' if invoice.move_type == 'out_invoice' else 'outbound'
            partner_type = 'customer' if invoice.move_type == 'out_invoice' else 'supplier'

            # NOTE: In Odoo 18, the reference field on account.payment is 'memo'
            payment = sudo_env['account.payment'].sudo().create({
                'payment_type': payment_type,
                'partner_type': partner_type,
                'partner_id': invoice.partner_id.id,
                'amount': amount,
                'currency_id': currency.id,
                'journal_id': bank_journal.id,
                'date': Date.today(),
                'memo': transaction_ref,
                'company_id': sudo_env.company.id,
            })
            payment.action_post()
            _logger.info('PaymentGateway | Payment "%s" posted.', payment.name)

            # Reconcile payment with invoice
            inv_lines = invoice.line_ids.filtered(
                lambda l: l.account_id.account_type in ('asset_receivable', 'liability_payable')
                and not l.reconciled
            )
            pay_lines = payment.move_id.line_ids.filtered(
                lambda l: l.account_id.account_type in ('asset_receivable', 'liability_payable')
                and not l.reconciled
            )
            if inv_lines and pay_lines:
                (inv_lines + pay_lines).reconcile()
                _logger.info('PaymentGateway | Reconciled "%s" with "%s".', payment.name, invoice.name)
            else:
                _logger.warning('PaymentGateway | No open lines to reconcile for invoice "%s".', invoice.name)

            gateway_vals.update({
                'payment_id': payment.id,
                'journal_entry_id': payment.move_id.id if payment.move_id else False,
            })
            record = GatewayModel.create(gateway_vals)
            invoice.invalidate_recordset()

            return json_response({
                'success': True,
                'message': 'Payment processed and reconciled successfully.',
                'transaction_ref': transaction_ref,
                'payment_name': payment.name,
                'invoice_name': invoice.name,
                'invoice_payment_state': invoice.payment_state,
                'gateway_record_id': record.id,
            })

        except Exception as exc:
            _logger.exception('PaymentGateway | Error during payment processing: %s', exc)
            return json_response({
                'success': False,
                'error': f'Internal server error: {str(exc)}',
                'hint': 'Check Odoo server logs for full traceback.',
            }, 500)