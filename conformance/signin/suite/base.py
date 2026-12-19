"""What the suite needs from each service, beyond the contract itself.

A10 says what a service answers. It does not say how a person types their
address into the service's own pages, how an administrator removes a role,
or how a card is issued, so each service has an adapter for those, in
services/<name>/adapter.py, whose class Adapter subclasses this one. The
suite never reads a service's cookies or pages through the adapter: every
judgement is made from what the proxy and the browser see. The features a
service declares come from the service itself, at GET /features (A10.4)."""


class Base:
    name = "base"
    # Ways a person may sign in that could change their session's limits.
    # 'default' is the plain sign-in; any other is tried by case 10 too.
    variants = ("default",)
    # The variant that ticks "Keep me signed in" (A10.4), or None when the
    # service's sign-in page has no such choice. Case 10 requires a session
    # from it to outlast sign_in.idle and to end at sign_in.absolute.
    keep = None

    def set_data_class(self, cls):
        """Runs the service as a server of data class cls, or as an ordinary
        server when cls is None, and returns True once it answers. Case 13
        runs the service as health-class and the other cases do not, because
        a health-class service asks every person for a second factor, which
        an adapter may complete in one browser only."""
        return False

    def second_factor_sign_in(self, suite, start, keep=False):
        """Opens start in a fresh browser context and signs a new staff
        member in with every factor a health-class service asks for. With
        keep, the last sign-in submits a choice to stay signed in, whether or
        not the page offers one. Returns (context, page, email, a note); the
        context is None when the adapter cannot."""
        return None, None, None, f"the {self.name} adapter cannot complete a second factor"

    def is_denied_page(self, location):
        """Whether a redirect to location is the service's own page that tells a
        signed-in person they lack access (A10.2), rather than a sign-in."""
        return False

    def delete_account(self, page, email):
        """Deletes the signed-in person's account in page, as the person or an
        administrator would, and returns a note; None when the adapter cannot."""
        return None

    def person(self, kind):
        """A fresh address for a person of a kind the fixture names (people)."""
        raise NotImplementedError

    def complete_sign_in(self, page, email, first_factor_only=False, variant="default"):
        """With page on the service's sign-in page, sign email in, and return
        once the browser has left the sign-in host. With first_factor_only,
        stop after the first factor and return 'asked' if the service asked
        for another, or 'done' if it did not."""
        raise NotImplementedError

    def remove_role(self, email, copy, role):
        """Remove a role from a person, as an administrator would."""
        raise NotImplementedError

    def issue_card(self, copy, role):
        """A URL that signs a browser in as a new card holding role in copy,
        or None when the adapter cannot issue one."""
        return None
