import asyncio
from datetime import datetime

from gdo.base.Method import Method
from gdo.core.GDT_String import GDT_String
from gdo.core.GDO_UserSetting import GDO_UserSetting
from gdo.base.Cache import Cache
from gdo.base.IPC import IPC
from gdo.payment.GDO_Order import GDO_Order
from gdo.payment.PaymentJournal import PaymentJournal
from gdo.payment_paypal.module_payment_paypal import module_payment_paypal


class capture(Method):

    def gdo_method_hidden(self) -> bool:
        return True

    def gdo_transactional(self):
        return False

    def gdo_needs_authentication(self):
        return True

    def gdo_parameters(self):
        return [GDT_String('order').maxlen(64).not_null(), GDT_String('token').maxlen(64),
                GDT_String('PayerID').maxlen(64)]

    async def gdo_execute(self):
        try:
            order = GDO_Order.for_user(self.param_val('order'), self._env_user)
            if order.gdo_val('order_status') == 'paid':
                return self.msg('msg_payment_complete')
            if order.gdo_val('order_status') == 'needs_review':
                return self.err('err_payment_needs_review')
            if order.gdo_val('order_processor') != 'payment_paypal':
                return self.err('err_payment_order')
            remote_id = order.gdo_val('order_remote_id')
            if self.param_val('token') and self.param_val('token') != remote_id:
                return self.err('err_payment_order')
            paypal = module_payment_paypal.instance()
            client = paypal.client()
            environment = 'sandbox' if client._sandbox else 'live'
            if order.payment_environment() != environment:
                return self.err('err_paypal_confirmation')
            token, price = order.gdo_val('order_token'), order.gdo_val('order_price')
            data = await asyncio.to_thread(client.get_order, remote_id)
            client.verify_order(data, remote_id, token, price)
            if data.get('status') == 'APPROVED':
                if order.get_item().gdo_payment_is_paused(self._env_user, order):
                    return self.err('err_payment_checkout_paused')
                await asyncio.to_thread(client.capture_order, remote_id, token)
                data = await asyncio.to_thread(client.get_order, remote_id)
            capture_id = client.verify_order(data, remote_id, token, price, completed=True)
            if paypal.journal_enabled():
                verified = data['purchase_units'][0]['payments']['captures'][0]
                occurred_at = None
                if isinstance(created := verified.get('create_time'), str):
                    try:
                        parsed = datetime.fromisoformat(created)
                        if parsed.utcoffset() is not None:
                            occurred_at = parsed
                    except ValueError:
                        pass
                PaymentJournal.record(provider='paypal', environment=environment,
                                      account='primary', kind='capture', reference=capture_id,
                                      evidence=remote_id, amount=verified['amount']['value'],
                                      currency=verified['amount']['currency_code'], order_id=order.get_id(),
                                      occurred_at=occurred_at)
            await order.complete(capture_id, environment=environment)
            if order.gdo_val('order_status') == 'needs_review':
                return self.err('err_payment_needs_review')
            settings = GDO_UserSetting.load_for_user(self._env_user)
            Cache.update_for(self._env_user)
            if 'credits' in settings:
                IPC.send('base.ipc_uset', (self._env_user.get_id(), 'credits', settings['credits']))
            return self.msg('msg_payment_complete')
        except ValueError:
            return self.err('err_paypal_confirmation')
