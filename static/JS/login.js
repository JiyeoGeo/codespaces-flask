document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("[data-toggle-password]").forEach(botao => {
        const campo = document.getElementById(botao.dataset.togglePassword);
        if (!campo) return;

        botao.addEventListener("click", () => {
            campo.type = campo.type === "password" ? "text" : "password";
            botao.setAttribute(
                "aria-label",
                campo.type === "password" ? "Exibir senha" : "Ocultar senha"
            );
        });
    });

    const senha = document.getElementById("senha");
    const aviso = document.getElementById("caps-lock");
    if (!senha || !aviso) return;

    const verificarCapsLock = evento => {
        aviso.hidden = !evento.getModifierState("CapsLock");
    };

    senha.addEventListener("keydown", verificarCapsLock);
    senha.addEventListener("keyup", verificarCapsLock);
    senha.addEventListener("blur", () => aviso.hidden = true);
});