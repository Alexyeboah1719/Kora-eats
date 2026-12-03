AuthUI.initPasswordToggles();
AuthUI.redirectIfLoggedIn();
const termsAccepted = () => document.getElementById("accept_terms").checked;
AuthUI.initGoogle(termsAccepted);
AuthUI.initTurnstile();

const termsBox = document.getElementById("terms-box");
fetch("/api/legal/terms").then((r) => r.json()).then((t) => {
  termsBox.textContent = `${t.title}\n\n${t.body}\n\n— Version ${t.version} —`;
}).catch(() => { termsBox.textContent = "Couldn't load the Terms and Conditions. Please refresh the page."; });
const form = document.getElementById("register-form");
const btn = document.getElementById("submit-btn");

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  AuthUI.hideAlert();
  if (form.password.value !== form.confirm_password.value) {
    return AuthUI.showAlert("Passwords do not match.");
  }
  if (!termsAccepted()) {
    return AuthUI.showAlert("Please read and accept the Terms and Conditions to create your account.");
  }
  const email = form.email.value.trim();
  AuthUI.setLoading(btn, true);
  const r = await AuthApi.register({
    full_name: form.full_name.value.trim(),
    email,
    phone: form.phone.value.trim(),
    password: form.password.value,
    confirm_password: form.confirm_password.value,
    accept_terms: true,
    turnstile_token: AuthUI.turnstileToken(),
  });
  AuthUI.resetTurnstile();
  if (r.ok) {
    const cfg = await AuthApi.config();
    // Test mode (OTP off): the account is already verified — send them straight to log in.
    if (cfg.ok && cfg.data && cfg.data.otp_required === false) {
      UI.toast("Account created — log in with your email and password.");
      return location.assign("/auth/login.html");
    }
    return location.assign(`/auth/verify-otp.html?email=${encodeURIComponent(email)}`);
  }
  AuthUI.showAlert(AuthApi.errorMessage(r));
  AuthUI.setLoading(btn, false, "Create account");
});
