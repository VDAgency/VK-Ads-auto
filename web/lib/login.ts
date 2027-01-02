/**
 * Вход живёт в окне на главной. Раздел личного кабинета (`#account`) едет в адресе: после
 * входа окно возвращает в него. `connect` — вход понадобился посреди подключения кабинета.
 */
export function goToLogin(reason: "1" | "connect" = "1", section = location.hash): void {
  location.href = `/?login=${reason}${section}`;
}
