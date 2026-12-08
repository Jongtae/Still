"""Phone input and remote login tunnel sessions, extracted from AgentService (#21, #1646).

AgentService remains the composition root and owns all mutable state. Each
entry point forwards here; calls within the moved code still go through the
service so existing callers and method patches retain their behavior.
"""

import subprocess
import threading

from .quickstart_service import LOG, msg, registrable_domain, remote_login


class TunnelSessions:
    """Phone input and remote login sessions over one owning service's existing state."""

    def __init__(self, service):
        self.service = service

    def phone_input_kinds(self):
        """``{kind: owner word}`` this install can open a phone link for, now."""
        service=self.service
        from . import phone_input
        kinds={}
        # Google consent itself is done on the desktop only (owner decision 2026-10-09, #1225).
        if callable(service.google_client_installer) and service.google_client_source!='environment':
            kinds[phone_input.GOOGLE_CLIENT]=msg('quickstart.own_google_client')
        return kinds

    def phone_input_session(self):
        service=self.service
        session=service._phone_input
        return session if session is not None and session.alive() else None

    def end_tunnel_sessions(self, reason='closed'):
        """End a live phone input or remote login session and its tunnel (#1380).

        Called when the server stops: a tunnel process outlives its server otherwise, and a
        provider that allows one tunnel at a time then refuses the next session's link (live
        2026-10-12: "비밀 입력 링크를 열지 못했습니다" after a restart).
        """
        service=self.service
        for session in (service.phone_input_session(),service.remote_login_session()):
            if session is None:continue
            try:session.finish(reason)
            except Exception as exc:
                LOG.warning('tunnel session not ended on stop (%s)',type(exc).__name__)

    def phone_input_started(self):
        """Whether a phone input link was ever started in this process: the tunnel gate stays closed from then on."""
        service=self.service
        return service._phone_input_started

    def start_phone_input(self, kind):
        """Open the one phone input session for ``kind`` and send its link to the paired Telegram chat.

        Returns the conversation's answer.  Raises ``ValueError`` (owner-facing)
        when the kind is not offered, Telegram is not paired, one is already
        open, no tunnel tool can be had or the link could not open or be delivered.
        """
        service=self.service
        from . import phone_input
        from .https_tunnel import tunnel_available
        kinds=service.phone_input_kinds()
        if kind not in kinds:raise ValueError(msg('quickstart_service.phone_link_unsupported'))
        cfg=service.store.config('telegram',{})
        if not (cfg.get('enabled') and isinstance(cfg.get('user_id'),int)):raise ValueError(phone_input.NOT_PAIRED_TEXT)
        popen=service.phone_input_popen or subprocess.Popen
        with service.lock:
            if service.phone_input_session() is not None:raise ValueError(phone_input.BUSY_TEXT)
            if popen is subprocess.Popen and not tunnel_available():raise ValueError(phone_input.NO_TUNNEL_TEXT)
            port=service.local_server_port
            if not isinstance(port,int):raise ValueError(phone_input.NO_PORT_TEXT)
            session=phone_input.PhoneInput(kind,kinds[kind],store=service.store,popen=popen)
            service._phone_input=session
            service._phone_input_started=True
        try:
            session.start(port)
        except phone_input.PhoneInputError as exc:
            session.finish('failed')
            raise ValueError(str(exc)) from None
        minutes=max(1,int(session.expires-session.clock())//60)
        text=phone_input.LINK_TEXT.format(label=session.label,minutes=minutes,link=session.link)
        try:service.telegram.call('sendMessage',{'chat_id':cfg['user_id'],'text':text,'link_preview_options':{'is_disabled':True}})
        except Exception as exc:
            # A link nobody received must not keep a public tunnel open.
            LOG.warning('phone input: link not sent (%s)',type(exc).__name__)
            session.finish('failed')
            raise ValueError(phone_input.TUNNEL_FAILED_TEXT) from None
        return phone_input.SENT_TEXT.format(minutes=minutes)

    def phone_input_client(self, session, body):
        """The phone page saves the owner's own Google client; the conversation is told (#1211)."""
        service=self.service
        from . import phone_input
        if session.kind!=phone_input.GOOGLE_CLIENT:raise ValueError(msg('quickstart_service.phone_client_link_invalid'))
        before=service.settings_snapshot()
        service.save_google_client({'client_json':body.get('client_json')})
        notice=service.settings_web_change_notice(msg('quickstart.own_google_client'),msg('quickstart_service.saved_verb'),before)
        if notice:service._conversation_notice(notice.replace(msg('quickstart_service.settings_location'),msg('quickstart_service.phone_link_location'),1))
        session.finish_later('done')
        return {'ok':True}

    def remote_login_session(self):
        """The current remote login session while it is alive, else None."""
        service=self.service
        session=service._remote_login
        return session if session is not None and session.alive() else None

    def remote_login_started(self):
        """Whether a remote login was ever started in this process: the tunnel gate stays closed from then on."""
        service=self.service
        return service._remote_login_started

    def start_remote_login(self, window, site, close, *, chat_id=None):
        """Start the one remote login session for login window ``window`` and return its link.

        ``close(reason)`` closes that window the way its opener does.  Raises
        ``remote_login.RemoteLoginError`` (owner-facing message) when one is
        already open, no tunnel tool can be had, the local port is unknown or the
        tunnel did not open.  ``chat_id`` must be the paired owner's chat when
        given; the link is sent there and nowhere else.
        """
        service=self.service
        from .https_tunnel import tunnel_available
        popen=service.remote_login_popen or subprocess.Popen
        with service.lock:
            if service.remote_login_session() is not None:raise remote_login.RemoteLoginError(remote_login.BUSY_TEXT)
            if popen is subprocess.Popen and not tunnel_available():raise remote_login.RemoteLoginError(remote_login.NO_TUNNEL_TEXT)
            port=service.local_server_port
            if not isinstance(port,int):raise remote_login.RemoteLoginError(remote_login.NO_PORT_TEXT)
            # #255: its end is said on the link message the owner got.
            session=remote_login.RemoteLogin(service.browser_profile,window,site,close,store=service.store,popen=popen,
                                             on_end=lambda reason:service._end_remote_login_link(session,reason))
            service._remote_login=session
            service._remote_login_started=True
        try:
            link=session.start(port)
        except remote_login.RemoteLoginError:
            # Review P2-1: the window and its prompt stay for the owner at the Mac; only the session ends.
            session.finish('failed')
            raise
        if chat_id is not None and not service._send_remote_login_link(session,chat_id):
            # A link nobody received must not keep a public tunnel open; the window stays (review P2-1).
            LOG.warning('remote login: link not delivered; closing site=%s',session.site)
            session.finish('failed')
            raise remote_login.RemoteLoginError(remote_login.TUNNEL_FAILED_TEXT)
        return link

    def _send_remote_login_link(self, session, chat_id):
        """Send the link to the paired owner's chat only; False when it was not sent."""
        service=self.service
        cfg=service.store.config('telegram',{})
        if not (cfg.get('enabled') and isinstance(cfg.get('user_id'),int) and chat_id==cfg['user_id']):return False
        text=remote_login.LINK_TEXT.format(site=session.site or msg('label.sign_in'),minutes=max(1,int(session.expires-session.clock())//60),link=session.link)
        try:sent=service.telegram.call('sendMessage',{'chat_id':chat_id,'text':text,'link_preview_options':{'is_disabled':True}})
        except Exception as exc:
            LOG.warning('remote login: link not sent (%s)',type(exc).__name__)
            return False
        message_id=sent.get('message_id') if isinstance(sent,dict) else None
        # The session may have ended while the send was in flight: then its end is said now.
        if isinstance(message_id,int) and not session.link_sent(chat_id,message_id):
            service._end_remote_login_link(session,session.reason)
        return True

    def _end_remote_login_link(self, session, reason):
        """#255: rewrite the sent link message, in place, to how the session ended; it never looks live after."""
        service=self.service
        sent=session.take_link_message()
        if sent is None:return
        text=remote_login.LINK_ENDED_TEXT.get(reason,remote_login.LINK_ENDED_TEXT['closed']).format(site=session.site or msg('label.sign_in'))
        try:service.telegram.edit_message_text(sent[0],sent[1],text)
        except Exception as exc:
            LOG.warning('remote login: link message not updated (%s)',type(exc).__name__)

    def _start_remote_login_for_work(self, work_id, nonce, chat_id, *, automatic=False):
        """The prompt's 휴대폰에서 로그인: start the session for this Work's offered window on its own thread."""
        service=self.service
        if service.remote_login_session() is not None:return False
        row=service._browser_login(work_id) or {}
        window=row.get('window')
        if not window or not service.browser_profile.login_window_known(window):return False
        site=row.get('landed_site') or row.get('site') or registrable_domain(row.get('host')) or ''
        # 완료 is the prompt's 로그인 완료; expiry is its own deadline passing (the work loop settles both).
        close=lambda reason:service._request_login_decision(work_id,nonce,'resume' if reason=='done' else 'expire')

        def run():
            opened=False
            try:
                service.start_remote_login(window,site,close,chat_id=chat_id)
                opened=True
            except remote_login.RemoteLoginError as exc:
                service._notify_owner(f'telegram:{chat_id}',str(exc))
            except Exception as exc:
                LOG.warning('remote login failed to start (%s)',type(exc).__name__)
                service._notify_owner(f'telegram:{chat_id}',remote_login.TUNNEL_FAILED_TEXT)
            finally:
                if opened or automatic:
                    try:service._show_phone_login_prompt(work_id,nonce,failed=not opened)
                    except Exception as exc:
                        LOG.warning('remote login: prompt not updated (%s)',type(exc).__name__)
        threading.Thread(target=run,name='agentos-remote-login-start',daemon=True).start()
        return True
