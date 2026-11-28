const loginForm = document.getElementById('login-form');
const registerForm = document.getElementById('register-form');
const loginErrorDiv = document.getElementById('login-error');
const tabButtons = document.querySelectorAll('.login-tab');

function showLoginError(message) {
    loginErrorDiv.textContent = message;
    loginErrorDiv.hidden = false;
}

function hideLoginError() {
    loginErrorDiv.hidden = true;
}

tabButtons.forEach((button) => {
    button.addEventListener('click', () => {
        tabButtons.forEach((btn) => btn.classList.remove('active'));
        button.classList.add('active');
        hideLoginError();

        const targetId = button.dataset.tab;
        loginForm.hidden = targetId !== 'login-form';
        registerForm.hidden = targetId !== 'register-form';
    });
});

async function submitAuthForm(url, payload) {
    hideLoginError();

    let response;
    try {
        response = await fetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
    } catch (error) {
        showLoginError(`не удалось связаться с сервером (${error.message})`);
        return;
    }

    if (!response.ok) {
        const errorBody = await response.json().catch(() => ({}));
        showLoginError(errorBody.detail || `сервер вернул статус ${response.status}`);
        return;
    }

    window.location.href = '/';
}

loginForm.addEventListener('submit', (event) => {
    event.preventDefault();
    const formData = new FormData(loginForm);
    submitAuthForm('/api/auth/login', {
        username: formData.get('username'),
        password: formData.get('password'),
    });
});

registerForm.addEventListener('submit', (event) => {
    event.preventDefault();
    const formData = new FormData(registerForm);
    submitAuthForm('/api/auth/register', {
        username: formData.get('username'),
        password: formData.get('password'),
        display_name: formData.get('display_name') || '',
    });
});
