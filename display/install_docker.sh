echo 'Installing Docker from the convenience script'
curl -sSL https://get.docker.com | sh

echo 'Enabling docker'
sudo systemctl enable docker
sudo systemctl start docker
