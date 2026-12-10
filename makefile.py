import os
import urllib.parse

def html_escape(text):
    """Escape HTML special characters to prevent breaking HTML structure"""
    return (text.replace('&', '&amp;')
                .replace('<', '&lt;')
                .replace('>', '&gt;')
                .replace('"', '&quot;')
                .replace("'", '&#x27;'))

def update_index_files(root_dir):
    # Iterate over all directories and files in the root directory

    for dir_name, _, file_list in os.walk(root_dir):
        # Check if 'index.html' is in the current directory
        if 'index.html' in file_list:
            # Extract the wrestler's name from the directory name
            wrestler_name = os.path.basename(dir_name)
            # Start creating the new text for the 'index.html' file
            move_list = ""
            move_text = ""
            nav_text = ""
            head_text = f"""
            <!DOCTYPE html>
            <html lang="en">
                <head>
                    <meta charset="UTF-8" />
                    <meta http-equiv="X-UA-Compatible" content="IE=edge" />
                    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
                    <meta
                        name="description"
                        content="A compendium of wrestling moves from {wrestler_name} of All Elite Wrestling. Video catalogue of {wrestler_name} finishers, {wrestler_name} signature moves, {wrestler_name} submissions, and tag team moves featuring {wrestler_name}."
                    />
                    <link rel="stylesheet" href="../../style.css" />
                    <title>{wrestler_name} Moves</title>

                    <!-- Global site tag (gtag.js) - Google Analytics -->
                    <script
                        async
                        src="https://www.googletagmanager.com/gtag/js?id=G-45DZXZZWFM"
                    ></script>
                    <script>
                        window.dataLayer = window.dataLayer || [];
                        function gtag() {{
                            dataLayer.push(arguments);
                        }}
                        gtag("js", new Date());

                        gtag("config", "G-45DZXZZWFM");
                    </script>
                </head>
                <body>
                    <header>
                        <a href="../../index.html">
                            <img class="logo" src="../../Graphics/allelitemoves.png" alt="Home"/>
                        </a>
                    </header>

                    <nav>
                        <a class="navitem" href="../../index.html">Home</a>
            """
            # Define the names of the subfolders to look for
            subfolders = ['Finishers', 'Signature Moves', 'Full Moveset', 'Tag Team Moves', 'Submissions', 'Super Finishers', 'Variants']
            # Iterate over the subfolders
            for subfolder in subfolders:
                # Construct the path to the subfolder
                subfolder_path = os.path.join(dir_name, subfolder)
                # Check if the subfolder exists
                if os.path.exists(subfolder_path):
                    # Get the list of files in the subfolder
                    files = os.listdir(subfolder_path)
                    # Filter out the video files (assuming they are '.mp4' files)
                    video_files = [file for file in files if file.endswith('.mp4')]
                    # Add the HTML code for the navigation item if there are video files
                    if video_files:
                        nav_text += f'<a class="navitem" href="#{subfolder.lower()}">{subfolder}</a>\n'
                    else:
                        # Add placeholder HTML code (commented out) if there are no video files
                        nav_text += f'<!-- <a class="navitem" href="#{subfolder.lower()}">{subfolder}</a> -->\n'
            # Add the rest of the navigation bar HTML code
            nav_text += """
                        <input
                            class="searchfield"
                            type="text"
                            id="searchInput"
                            placeholder="Search"
                        />
                        <script>
                            document
                                .getElementById("searchInput")
                                .addEventListener("input", function () {
                                    var searchTerm = this.value.toLowerCase();
                                    var videos = document.getElementsByClassName("video");

                                    for (var i = 0; i < videos.length; i++) {
                                        var title = videos[i]
                                            .querySelector("video")
                                            .getAttribute("aria-label")
                                            .toLowerCase();

                                        if (title.includes(searchTerm)) {
                                            videos[i].style.display = "";
                                        } else {
                                            videos[i].style.display = "none";
                                        }
                                    }
                                });
                        </script>
                    </nav>
                    <details><summary class="textheading">Text Move List</summary>
            """
            nav_text += """<script>document.addEventListener("DOMContentLoaded", function() {
                let lazyVideos = [...document.querySelectorAll("video.lazy")]
                    if ("IntersectionObserver" in window) {
                    let lazyVideoObserver = new IntersectionObserver(function(entries) {
                        entries.forEach(function(video) {
                        if (video.isIntersecting) {
                            for (let source in video.target.children) {
                            let videoSource = video.target.children[source];
                            if (typeof videoSource.tagName === "string" && videoSource.tagName === "SOURCE") {
                                videoSource.src = videoSource.dataset.src;
                            }
                            }

                            video.target.load();
                            video.target.classList.remove("lazy");
                            lazyVideoObserver.unobserve(video.target);
                        }
                        });
                    });

                    lazyVideos.forEach(function(lazyVideo) {
                        lazyVideoObserver.observe(lazyVideo);
                    });
                    }
                    });</script>"""

           # Define the names of the subfolders to look for
            subfolders = ['Finishers', 'Signature Moves', 'Full Moveset', 'Tag Team Moves', 'Submissions', 'Super Finishers', 'Variants']
            # Iterate over the subfolders
            for subfolder in subfolders:
                # Construct the path to the subfolder
                subfolder_path = os.path.join(dir_name, subfolder)
                # Check if the subfolder exists
                if os.path.exists(subfolder_path):
                    # Get the list of files in the subfolder
                    files = os.listdir(subfolder_path)
                    # Filter out the video files (assuming they are '.mp4' files)
                    file_names = [file for file in files if file.endswith('.mp4')]
                    # Construct the relative paths to the video files
                    file_paths = [os.path.join(f"./{subfolder}", file) for file in file_names]
        
                    # Only add the textheading and videoset divs if there are video files
                    if file_names:
                        move_text += f"""
                        <div id="{subfolder.lower()}" class="textheading">{subfolder}</div>
                        <hr />
                        <div class="videoset">
                        """
                        move_list += f"""<div class=movelistheader>{subfolder}</div><br />
                        """
        
                    # Add each video within the videoset div
                    for file_name, file_path in zip(file_names, file_paths):
                        # Split the file name at the first occurrence of '- ' and remove the file extension
                        aria_label = file_name.split('- ', 1)[-1].replace('.mp4', '')

                        # HTML escape the aria_label and move name for safety
                        aria_label_escaped = html_escape(aria_label)

                        # URL encode the file path for proper handling of special characters
                        file_path_encoded = f"./{subfolder}/" + urllib.parse.quote(file_name.encode('utf-8'))

                        move_list += f"""<div class=movename>{aria_label_escaped} </div><br />
                        """
                        move_text += f"""
                        <div class="video">
                            <video class="lazy" height="400px"
                                muted
                                autoplay
                                loop
                                playsinline
                                poster="../../Black_square.jpg"
                                aria-label="{aria_label_escaped}">
                                <source data-src="{file_path_encoded}" type="video/mp4">
                            </video>
                        </div>
                        """
                        
                        # Close the videoset div after all videos have been added
                    move_text += "</div>"
            # Add the footer to the 'index.html' file
            movelist_text = f""" <div class=movelist>
            {move_list}
            </div>
            </details>
            """

            footer_text = f"""
		        <footer>
                    All media is owned by All Elite Wrestling. <br />
                    This page is a noncommercial project for reference and educational
                    purposes only.<br />
                    All Elite Moves is created and maintained by Carson Firth and cajunrabbit
                    <br />
                    For any inquiries, contact carsonfirth@gmail.com or x.com/cajunrabbit
                    <br /><br /><br />
                    <img class="cf" src="../../Graphics/Carson_Symbol-100px.png" alt="CF Logo" />
		        </footer>
            </body>
            </html>
            """
            # Write the new text to the 'index.html' file
            with open(os.path.join(dir_name, 'index.html'), 'w', encoding='utf-8') as file:
                file.write(head_text)
                file.write(nav_text)
                file.write(movelist_text)
                file.write(move_text)
                file.write(footer_text)


update_index_files('./men')
update_index_files('./women')