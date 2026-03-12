{
    'name': 'Bank Payment Gateway',
    'version': '18.0.1.0.0',
    'category': 'Accounting/Payment',
    'summary': 'Payment Gateway Integration & Reconciliation',
    'description': """
        Receives payment confirmations via POST API from bank/payment gateway,
        auto-validates, records payments, reconciles invoices, and logs responses.
    """,
    'author': 'Custom',
    'depends': ['account', 'mail'],
    'data': [
        'security/ir.model.access.csv',
        'security/security.xml',
        'views/bank_payment_gateway_views.xml',
        'views/menu.xml',
    ],
    'installable': True,
    'application': False,
    'license': 'LGPL-3',
}
