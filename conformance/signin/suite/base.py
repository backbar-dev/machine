"""What the suite needs from each service, beyond the contract itself.

A10 says what a service answers. It does not say how a person types their
address into the service's own pages, how an administrator removes a role,
or how a card is issued, so each service has an adapter for those, in
services/<name>/adapter.py, whose class Adapter subclasses this one. The
suite never reads a service's cookies or pages through the adapter: every
judgement is made from what the proxy and the browser see."""


class Base:
    name = "base"
    # The features the service declares to the platform (A10.4, A10.5), or
    # None when the service has no way to declare one.
    declared = None
    # The optional extensions the service implements: network, card, directory.
    extensions = set()
    # Ways a person may sign in that could change their session's limits.
    # 'default' is the plain sign-in; any other is tried by case 10 too.
    variants = ("default",)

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
