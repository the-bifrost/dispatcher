# Scripts Utilitários

Scripts auxiliares para ambiente, testes seriais e cadastro de dispositivos:

* **`install-docker.sh`**: instala o Docker oficialmente e adiciona o usuário atual ao grupo `docker`. Uso: `sudo ./script/install-docker.sh`.
* **`setup_python_env.sh`**: instala `python3-venv` (se necessário) e cria o ambiente virtual `.venv` na raiz do projeto. Uso: `./script/setup_python_env.sh`.
* **`setup_serial_test_ports.sh`**: instala o `socat` (se necessário) e cria um par de portas seriais virtuais (`/dev/pts/X` ↔ `/dev/pts/Y`) sem eco para testar os protocolos ESP-NOW e LoRa sem hardware físico. Uso: `./script/setup_serial_test_ports.sh`.
* **`register_device.py`**: inicializa o banco SQLite (se ainda não existir), cadastra um dispositivo e gera seu token de autenticação. Uso:

```bash
python script/register_device.py <id> <protocol> '<config_json>' [-c config] [-d data]
```
